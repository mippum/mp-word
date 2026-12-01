from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

try:
    from PIL import Image, UnidentifiedImageError
except ImportError:
    Image = None
    UnidentifiedImageError = OSError


PROJECT_DIR = Path(__file__).resolve().parent
SCENE_HINTS_PATH = PROJECT_DIR / "scene_hints.json"
OUTPUT_DIR = PROJECT_DIR / "new"
LOG_DIR = PROJECT_DIR / "logs"

TIMEOUT_SECONDS = 20 * 60
REASONING_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
SERVICE_ERROR_LINE_PATTERN = re.compile(
    r"^\s*(?:(?:\d{4}-\d{2}-\d{2}T\S+)\s+)?"
    r"(?:ERROR|FATAL)(?:\s*:|\s+[A-Za-z0-9_.:-]+\s*:)",
    re.IGNORECASE,
)
USAGE_LIMIT_PATTERN = re.compile(
    r"(?:you(?:['\N{RIGHT SINGLE QUOTATION MARK}])?ve hit your usage limit"
    r"|usage_limit_(?:reached|exceeded)"
    r"|usage limit has been reached)",
    re.IGNORECASE,
)
USAGE_LIMIT_RESET_AT_PATTERN = re.compile(
    r"(?:resets_at|resetsAt)\\?[\"']?\s*:\s*(\d+)",
    re.IGNORECASE,
)
MODEL_CAPACITY_PATTERN = re.compile(
    r"selected model is at capacity",
    re.IGNORECASE,
)
KST = timezone(timedelta(hours=9), name="KST")

MODEL = "gpt-5.6-luna"
# MODEL = "gpt-6-astra"
# MODEL = "gpt-5.6-sol"
# MODEL = "gpt-5.6-terra"
# MODEL = "gpt-5.6-luna"

REFERENCE_PATHS = (
    PROJECT_DIR / "ref" / "abandon.png",
    PROJECT_DIR / "ref" / "able.png",
    PROJECT_DIR / "ref" / "operations.png",
)

WORD_PATTERN = re.compile(r"^[A-Za-z][A-Za-z'-]*$")
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def extract_usage_limit_reset_at(output: str) -> int | None:
    match = USAGE_LIMIT_RESET_AT_PATTERN.search(output)
    if match is None:
        return None
    return int(match.group(1))


def is_service_error_line(output: str) -> bool:
    """Return true only for Codex CLI/service error lines, not echoed commands."""
    return SERVICE_ERROR_LINE_PATTERN.search(output) is not None


def is_usage_limit_error(output: str) -> bool:
    return (
        is_service_error_line(output)
        and USAGE_LIMIT_PATTERN.search(output) is not None
    )


def is_model_capacity_error(output: str) -> bool:
    return (
        is_service_error_line(output)
        and MODEL_CAPACITY_PATTERN.search(output) is not None
    )


def format_usage_limit_reset_time(reset_at: int) -> str:
    reset_time = datetime.fromtimestamp(reset_at, tz=timezone.utc).astimezone(KST)
    return reset_time.strftime("%Y-%m-%d %H:%M:%S KST")


@dataclass(frozen=True)
class PngValidation:
    ok: bool
    message: str
    width: int = 0
    height: int = 0


@dataclass(frozen=True)
class WordResult:
    word: str
    status: str
    message: str


def resolve_codex_executable() -> Path | None:
    """Find Codex even when an IDE does not inherit Codex Desktop's PATH."""
    candidates: list[Path] = []

    override = os.environ.get("CODEX_EXECUTABLE", "").strip().strip('"')
    if override:
        candidates.append(Path(override).expanduser())

    path_match = shutil.which("codex")
    if path_match:
        candidates.append(Path(path_match))

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        local_root = Path(local_app_data)
        desktop_bin = local_root / "OpenAI" / "Codex" / "bin"
        if desktop_bin.is_dir():
            candidates.extend(
                sorted(
                    desktop_bin.glob("*/codex.exe"),
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
            )
        candidates.extend(
            (
                desktop_bin / "codex.exe",
                local_root / "Programs" / "Codex" / "codex.exe",
                local_root / "Microsoft" / "WinGet" / "Links" / "codex.exe",
            )
        )

    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        normalized = os.path.normcase(str(resolved))
        if normalized in seen:
            continue
        seen.add(normalized)
        if resolved.is_file():
            return resolved
    return None


def filename_for_word(word: str) -> str:
    return word.replace("'", "") + ".png"


def validate_reasoning_effort(value: object) -> str:
    if not isinstance(value, str) or value not in REASONING_EFFORTS:
        allowed = ", ".join(REASONING_EFFORTS)
        raise ValueError(f"reasoning_effort must be one of: {allowed}")
    return value


def load_scene_hints() -> tuple[str, dict[str, str]]:
    document = json.loads(SCENE_HINTS_PATH.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError("scene_hints.json must be a JSON object")
    expected_keys = {"reasoning_effort", "scene_hints"}
    actual_keys = set(document)
    if actual_keys != expected_keys:
        missing = sorted(expected_keys - actual_keys)
        extra = sorted(actual_keys - expected_keys)
        raise ValueError(
            "scene_hints.json top-level keys are invalid; "
            f"missing={missing}, extra={extra}"
        )

    reasoning_effort = validate_reasoning_effort(document["reasoning_effort"])
    payload = document["scene_hints"]
    if not isinstance(payload, dict):
        raise ValueError("scene_hints must be a JSON object")

    scene_hints: dict[str, str] = {}
    filenames: dict[str, str] = {}
    for raw_word, raw_hint in payload.items():
        if not isinstance(raw_word, str):
            raise ValueError("every scene_hints.json key must be a string")
        word = raw_word.strip().lower()
        if raw_word != word or not WORD_PATTERN.fullmatch(word):
            raise ValueError(
                f"invalid scene_hints.json word key {raw_word!r}; use lowercase English words"
            )
        filename = filename_for_word(word).lower()
        if filename.removesuffix(".png").upper() in WINDOWS_RESERVED_NAMES:
            raise ValueError(f"{word!r} cannot be used as a Windows filename")
        if filename in filenames and filenames[filename] != word:
            raise ValueError(
                f"words {filenames[filename]!r} and {word!r} map to the same PNG filename"
            )
        if not isinstance(raw_hint, str) or len(raw_hint.strip()) < 30:
            raise ValueError(f"scene hint for {word!r} is missing or too short")
        filenames[filename] = word
        scene_hints[word] = raw_hint.strip()
    return reasoning_effort, scene_hints


def replace_with_retries(source: Path, destination: Path) -> None:
    for attempt in range(10):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.25)


def remove_completed_scene_hint(word: str) -> None:
    document = json.loads(SCENE_HINTS_PATH.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError("scene_hints.json must be a JSON object")
    if set(document) != {"reasoning_effort", "scene_hints"}:
        raise ValueError(
            "scene_hints.json changed to an unsupported structure while running"
        )
    validate_reasoning_effort(document["reasoning_effort"])
    scene_hints = document["scene_hints"]
    if not isinstance(scene_hints, dict):
        raise ValueError("scene_hints must be a JSON object")
    if word not in scene_hints:
        raise ValueError(
            f"completed word {word!r} is no longer present in scene_hints.json"
        )

    del scene_hints[word]
    temporary_path = SCENE_HINTS_PATH.with_name(
        f".{SCENE_HINTS_PATH.name}.{os.getpid()}.tmp"
    )
    try:
        temporary_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        replace_with_retries(temporary_path, SCENE_HINTS_PATH)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def validate_references() -> tuple[Path, ...]:
    missing = [path for path in REFERENCE_PATHS if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "reference image not found: " + ", ".join(str(path) for path in missing)
        )
    return tuple(path.resolve() for path in REFERENCE_PATHS)


def build_codex_command(
    references: Sequence[Path],
    codex_executable: Path,
    reasoning_effort: str,
) -> list[str]:
    reasoning_effort = validate_reasoning_effort(reasoning_effort)
    command = [
        str(codex_executable),
        "exec",
        "--ephemeral",
        "--color",
        "never",
        "--skip-git-repo-check",
        "--cd",
        str(PROJECT_DIR),
        "--model",
        MODEL,
        "--config",
        f'model_reasoning_effort="{reasoning_effort}"',
        "--approve-for-me",
    ]
    for reference in references:
        command.extend(("--image", str(reference)))
    command.extend(("--", "-"))
    return command


def stream_codex(
    command: Sequence[str],
    prompt: str,
    label: str,
    log_path: Path,
) -> tuple[int, bool, bool, int | None, bool]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        log.write(
            f"COMMAND\n{shlex.join(command[:-1])} <PROMPT>"
            f"\n\nPROMPT\n{prompt}\n\nOUTPUT\n"
        )
        log.flush()
        try:
            process = subprocess.Popen(
                command,
                cwd=PROJECT_DIR,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as error:
            message = f"Could not start Codex: {error}\n"
            print(f"[{label}] {message}", end="", file=sys.stderr)
            log.write(message)
            return 127, False, False, None, False

        assert process.stdout is not None
        lines: queue.Queue[str | None] = queue.Queue()

        def read_output() -> None:
            assert process.stdout is not None
            for output_line in process.stdout:
                lines.put(output_line)
            lines.put(None)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        assert process.stdin is not None
        try:
            process.stdin.write(prompt)
            process.stdin.close()
        except (BrokenPipeError, OSError):
            try:
                process.stdin.close()
            except OSError:
                pass

        deadline = time.monotonic() + TIMEOUT_SECONDS
        next_progress_notice = time.monotonic() + 30
        stream_finished = False
        timed_out = False
        usage_limit_hit = False
        usage_limit_reset_at: int | None = None
        model_capacity_hit = False

        while not stream_finished:
            try:
                output_line = lines.get(timeout=0.25)
            except queue.Empty:
                now = time.monotonic()
                if not timed_out and now >= deadline:
                    timed_out = True
                    process.kill()
                    message = f"Timed out after {TIMEOUT_SECONDS / 60:.0f} minutes.\n"
                    print(f"[{label}] {message}", end="", file=sys.stderr)
                    log.write(message)
                    log.flush()
                elif not timed_out and now >= next_progress_notice:
                    message = "AI is still working; no keyboard input is required.\n"
                    print(f"[{label}] {message}", end="")
                    log.write(message)
                    log.flush()
                    next_progress_notice = now + 30
                continue
            if output_line is None:
                stream_finished = True
                continue
            if output_line.strip() in {
                "Reading additional input from stdin...",
                "Reading prompt from stdin...",
            }:
                print(
                    f"[{label}] prompt sent; AI is working "
                    "(no keyboard input is required)."
                )
                log.write(output_line)
                log.flush()
                next_progress_notice = time.monotonic() + 30
                continue
            print(f"[{label}] {output_line}", end="")
            log.write(output_line)
            log.flush()
            if is_usage_limit_error(output_line):
                usage_limit_hit = True
                usage_limit_reset_at = extract_usage_limit_reset_at(output_line)
                try:
                    process.kill()
                except OSError:
                    pass
                if usage_limit_reset_at is None:
                    message = (
                        "Usage limit reached; the service did not provide a "
                        "reset time. Stopping this Codex process and all "
                        "remaining image generation.\n"
                    )
                else:
                    reset_time = format_usage_limit_reset_time(
                        usage_limit_reset_at
                    )
                    message = (
                        f"Usage limit reached; available again at {reset_time}. "
                        "Stopping this Codex process and all remaining image "
                        "generation.\n"
                    )
                print(f"[{label}] {message}", end="", file=sys.stderr)
                log.write(message)
                log.flush()
                break
            if is_model_capacity_error(output_line):
                model_capacity_hit = True
                try:
                    process.kill()
                except OSError:
                    pass
                message = (
                    "Selected model is at capacity; stopping this Codex "
                    "process and all remaining image generation.\n"
                )
                print(f"[{label}] {message}", end="", file=sys.stderr)
                log.write(message)
                log.flush()
                break
            next_progress_notice = time.monotonic() + 30

        return_code = process.wait()
        reader.join(timeout=1)
        return (
            return_code,
            timed_out,
            usage_limit_hit,
            usage_limit_reset_at,
            model_capacity_hit,
        )


def build_image_prompt(
    word: str,
    scene_hint: str,
    output_path: Path,
) -> str:
    return f"""
Generate exactly one final image asset for the English word {word!r}.

Use the installed imagegen skill and its built-in image-generation tool. This is a
new raster illustration, not an SVG, diagram, contact sheet, or code placeholder.
Call the image-generation tool exactly once. Do not generate a variant, edit the
generated image, or call image generation again, even if the result is imperfect
or a later save or validation step fails.
The attached images are style references only. Do not edit or copy their subjects.
The references are already attached and visible; do not inspect them with local
Python, Pillow, ImageMagick, or other shell commands.

Scene direction loaded from scene_hints.json:
{scene_hint}

Visual contract:
- minimalist educational black line art matching the references
- one centered cohesive scene with generous empty margin
- crisp, confident outlines and a simple readable silhouette
- a subtly sharper, more mature visual character: favor natural proportions,
  controlled straight segments, gently angular contours, and clearly defined
  corners where the subject naturally has them
- keep curves where anatomically or structurally appropriate, but avoid making
  people and objects uniformly soft, inflated, circular, or pill-shaped
- avoid chibi, kawaii, bubbly, preschool-cartoon, mascot, and toy-like styling;
  do not use oversized round heads, stubby rounded limbs, or excessively round
  facial features
- the sharper quality must remain restrained and approachable, never jagged,
  aggressive, photorealistic, or mechanically geometric
- solid, fully opaque pure white background with no alpha transparency
- black and white pixels only; no color, gray shading, gradients, hatching,
  shadows, textures, or patterned background
- no words, letters, numbers, captions, labels, fake writing, logos, or watermark
- no border, grid, panels, split image, or rendered background pattern

Output contract:
- save the single chosen PNG exactly to: {output_path}
- the output path is authorized; replace only that file if it already exists
- do not create any other project artifact
- do not modify words.txt, scene_hints.json, source code, documentation, ref/, or
  any unrelated file
- do not run any Git command
- confirm that the subject is not cut off and has generous white margin
- finish only after the exact target file exists as a valid opaque white-background PNG
""".strip()


def flatten_png_to_white(path: Path) -> None:
    if Image is None:
        raise RuntimeError("Pillow is required to process PNG files")
    temporary_path = path.with_name(f".{path.name}.white.tmp")
    try:
        with Image.open(path) as image:
            image.load()
            if image.mode == "RGB" and "transparency" not in image.info:
                return
            with image.convert("RGBA") as rgba:
                with Image.new("RGB", rgba.size, (255, 255, 255)) as flattened:
                    flattened.paste(rgba, mask=rgba.getchannel("A"))
                    flattened.save(temporary_path, format="PNG", optimize=True)
        temporary_path.replace(path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def validate_png(path: Path) -> PngValidation:
    if not path.is_file():
        return PngValidation(False, "target file does not exist")
    if Image is None:
        return PngValidation(False, "Pillow is required to validate PNG files")

    try:
        with Image.open(path) as probe:
            if probe.format != "PNG":
                return PngValidation(False, f"expected PNG, got {probe.format}")
            probe.verify()

        with Image.open(path) as image:
            image.load()
            width, height = image.size
            if width < 512 or height < 512:
                return PngValidation(
                    False, f"image is too small: {width}x{height}", width, height
                )
            if image.mode not in ("L", "RGB"):
                return PngValidation(
                    False,
                    f"PNG must be opaque grayscale or RGB, got mode {image.mode}",
                    width,
                    height,
                )

            rgb = image.convert("RGB")
            edge_values = (
                rgb.crop((0, 0, width, 1)).tobytes()
                + rgb.crop((0, height - 1, width, height)).tobytes()
                + rgb.crop((0, 1, 1, height - 1)).tobytes()
                + rgb.crop((width - 1, 1, width, height - 1)).tobytes()
            )
            edge_pixels = len(edge_values) // 3
            white_edge_pixels = sum(
                edge_values[offset] >= 247
                and edge_values[offset + 1] >= 247
                and edge_values[offset + 2] >= 247
                for offset in range(0, len(edge_values), 3)
            )
            edge_ratio = white_edge_pixels / max(edge_pixels, 1)
            if edge_ratio < 0.90:
                return PngValidation(
                    False,
                    f"white margin is too small ({edge_ratio:.1%} of edge pixels white)",
                    width,
                    height,
                )

            sample = rgb.copy()
            sample.thumbnail((256, 256), Image.Resampling.NEAREST)
            sample_bytes = sample.tobytes()
            colored = max_delta = 0
            sample_count = len(sample_bytes) // 3
            for offset in range(0, len(sample_bytes), 3):
                red, green, blue = sample_bytes[offset : offset + 3]
                delta = max(red, green, blue) - min(red, green, blue)
                max_delta = max(max_delta, delta)
                if delta > 48:
                    colored += 1
            colored_ratio = colored / max(sample_count, 1)
            if max_delta > 96 or colored_ratio > 0.005:
                return PngValidation(
                    False,
                    (
                        "visible color was detected "
                        f"(max channel delta {max_delta}, ratio {colored_ratio:.2%})"
                    ),
                    width,
                    height,
                )

            return PngValidation(
                True,
                f"valid {width}x{height} opaque white-background monochrome PNG",
                width,
                height,
            )
    except (OSError, UnidentifiedImageError, ValueError) as error:
        return PngValidation(False, f"PNG validation error: {error}")


def file_digest(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore_previous_output(
    output_path: Path, previous_file_bytes: bytes | None
) -> str:
    if previous_file_bytes is not None:
        output_path.write_bytes(previous_file_bytes)
        return " Previous file was restored."
    if output_path.is_file():
        output_path.unlink()
        return " Incomplete new file was removed."
    return ""


def generate_word(
    word: str,
    scene_hint: str,
    references: Sequence[Path],
    run_stamp: str,
    codex_executable: Path,
    reasoning_effort: str,
) -> WordResult:
    output_path = OUTPUT_DIR / filename_for_word(word)
    previous_file_bytes = output_path.read_bytes() if output_path.is_file() else None
    original_digest = file_digest(output_path)
    prompt = build_image_prompt(word, scene_hint, output_path)
    command = build_codex_command(references, codex_executable, reasoning_effort)
    log_path = LOG_DIR / f"{run_stamp}-{filename_for_word(word)[:-4]}-attempt-1.log"
    print(f"\n[{word}] generation 1/1")
    print(f"[{word}] output: {output_path}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (
        return_code,
        timed_out,
        usage_limit_hit,
        usage_limit_reset_at,
        model_capacity_hit,
    ) = stream_codex(command, prompt, word, log_path)

    if usage_limit_hit:
        restore_note = restore_previous_output(output_path, previous_file_bytes)
        if usage_limit_reset_at is None:
            reset_note = "reset time unavailable"
        else:
            reset_note = (
                "available again at "
                f"{format_usage_limit_reset_time(usage_limit_reset_at)}"
            )
        return WordResult(
            word,
            "usage_limit",
            (
                f"Codex usage limit reached; {reset_note}; see {log_path}."
                f"{restore_note}"
            ).strip(),
        )

    if model_capacity_hit:
        restore_note = restore_previous_output(output_path, previous_file_bytes)
        return WordResult(
            word,
            "model_capacity",
            (
                f"Selected model is at capacity; see {log_path}."
                f"{restore_note}"
            ).strip(),
        )

    if timed_out:
        restore_note = restore_previous_output(output_path, previous_file_bytes)
        return WordResult(
            word,
            "failed",
            f"Codex process timed out; see {log_path}.{restore_note}".strip(),
        )
    if return_code != 0:
        restore_note = restore_previous_output(output_path, previous_file_bytes)
        return WordResult(
            word,
            "failed",
            f"Codex exited with status {return_code}; see {log_path}.{restore_note}".strip(),
        )

    if file_digest(output_path) == original_digest:
        message = "target PNG was not replaced with a newly generated image"
        print(f"[{word}] validation failed: {message}", file=sys.stderr)
        return WordResult(word, "failed", f"{message}; see {log_path}")

    try:
        flatten_png_to_white(output_path)
    except (OSError, RuntimeError, UnidentifiedImageError, ValueError) as error:
        message = (
            f"could not flatten PNG onto white: {error}; generated PNG was kept "
            "for manual review and no new image was generated"
        )
        print(f"[{word}] validation failed: {message}", file=sys.stderr)
        return WordResult(word, "failed", f"{message}; see {log_path}")

    validation = validate_png(output_path)
    if validation.ok:
        return WordResult(
            word,
            "generated",
            f"{validation.message}; log: {log_path}",
        )

    message = (
        f"{validation.message}; generated PNG was kept for manual review and "
        "no new image was generated"
    )
    print(f"[{word}] validation failed: {message}", file=sys.stderr)
    return WordResult(word, "failed", f"{message}; see {log_path}")


def print_summary(results: Sequence[WordResult]) -> None:
    print("\nSummary")
    print("-" * 72)
    for result in results:
        print(f"{result.word:<16} {result.status:<10} {result.message}")
    generated = sum(result.status == "generated" for result in results)
    failed = sum(result.status == "failed" for result in results)
    stopped = sum(
        result.status in {"usage_limit", "model_capacity"} for result in results
    )
    print("-" * 72)
    print(f"generated={generated}, failed={failed}, stopped={stopped}")
    print(f"finished_at={datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S KST')}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    if len(sys.argv) != 1:
        print("usage: python gen_img_with_codex.py", file=sys.stderr)
        return 2
    if Image is None:
        print("error: Pillow is required: python -m pip install Pillow", file=sys.stderr)
        return 2

    codex_executable = resolve_codex_executable()
    if codex_executable is None:
        print(
            "error: Codex CLI executable not found in PATH or the Codex Desktop "
            "installation directory",
            file=sys.stderr,
        )
        return 2

    try:
        reasoning_effort, scene_hints = load_scene_hints()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if not scene_hints:
        print(f"scene hints: {SCENE_HINTS_PATH}")
        print("nothing to generate: scene_hints is empty")
        return 0

    try:
        references = validate_references()
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    print(f"project: {PROJECT_DIR}")
    print(f"codex: {codex_executable}")
    print(f"scene hints: {SCENE_HINTS_PATH}")
    print(f"reasoning effort: {reasoning_effort}")
    print(f"words: {', '.join(scene_hints)}")
    print("generate one independent PNG per scene hint")
    run_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    results: list[WordResult] = []
    for word, scene_hint in scene_hints.items():
        checkpoint_failed = False
        result = generate_word(
            word,
            scene_hint,
            references,
            run_stamp,
            codex_executable,
            reasoning_effort,
        )
        if result.status == "generated":
            try:
                remove_completed_scene_hint(word)
            except (OSError, ValueError, json.JSONDecodeError) as error:
                result = WordResult(
                    word,
                    "failed",
                    f"PNG generated but could not remove scene hint: {error}",
                )
                checkpoint_failed = True
                print(f"[{word}] error: {result.message}", file=sys.stderr)
            else:
                print(f"[{word}] removed from {SCENE_HINTS_PATH.name}")
        results.append(result)
        if result.status in {"usage_limit", "model_capacity"}:
            break
        if checkpoint_failed:
            break
    print_summary(results)
    return 1 if any(
        result.status in {"failed", "usage_limit", "model_capacity"}
        for result in results
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main())
