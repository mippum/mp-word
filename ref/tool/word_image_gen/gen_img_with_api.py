from __future__ import annotations

import base64
import binascii
import json
import os
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

try:
    import openai
except ImportError:
    openai = None

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from gen_img_with_codex import (
    KST,
    LOG_DIR,
    OUTPUT_DIR,
    PROJECT_DIR,
    SCENE_HINTS_PATH,
    WordResult,
    filename_for_word,
    flatten_png_to_white,
    load_scene_hints,
    remove_completed_scene_hint,
    replace_with_retries,
    validate_png,
    validate_references,
)


SIZE = "1024x1024"
QUALITY = "low"
BACKGROUND = "opaque"
OUTPUT_FORMAT = "png"
TIMEOUT_SECONDS = 20 * 60

MODEL = "gpt-image-2.5-flare"
# MODEL = "gpt-image-2.5-flare"
# MODEL = "gpt-image-2.5-sunburst"
# MODEL = "gpt-image-2"
# MODEL = "gpt-image-1-mini" # 이미지 결과가 너무 안 좋음
# MODEL = "gpt-image-1.5"
# MODEL = "chatgpt-image-latest"



# Reference images improve style matching but add image-input token charges.
# Keep this off for the low-cost text-to-image path estimated in the README.
USE_REFERENCE_IMAGES = False
SECRETS_PATH = Path.home() / ".secrets" / "openai.env"
USAGE_LOG_PATH = LOG_DIR / "api-usage.jsonl"
PRICING_AS_OF = "2026-10-24"

STOP_STATUSES = {"rate_limit", "authentication", "permission"}

GPT_IMAGE_25_TOKEN_PRICES = {
    "text_input_per_million": 5.0,
    "image_input_per_million": 8.0,
    "image_output_per_million": 30.0,
}
GPT_IMAGE_1_MINI_TOKEN_PRICES = {
    "text_input_per_million": 2.0,
    "image_input_per_million": 2.5,
}
GPT_IMAGE_1_MINI_OUTPUT_PRICES = {
    ("low", "1024x1024"): 0.005,
    ("low", "1024x1536"): 0.006,
    ("low", "1536x1024"): 0.006,
    ("medium", "1024x1024"): 0.011,
    ("medium", "1024x1536"): 0.015,
    ("medium", "1536x1024"): 0.015,
    ("high", "1024x1024"): 0.036,
    ("high", "1024x1536"): 0.052,
    ("high", "1536x1024"): 0.052,
}


def build_image_prompt(
    word: str, scene_hint: str, use_reference_images: bool = False
) -> str:
    style_context = (
        "The supplied images are style references only. Do not edit, combine, "
        "trace, or copy their subjects."
        if use_reference_images
        else "Follow the visual contract below as the complete style specification."
    )
    return f"""
Generate exactly one new raster illustration for the English word {word!r}.

{style_context} Create a completely new scene following this direction:

{scene_hint}

Visual contract:
- minimalist educational black line art matching the reference images
- one centered cohesive scene with generous empty margin
- crisp, confident outlines and a simple readable silhouette
- natural proportions, controlled straight segments, gently angular contours,
  and clearly defined corners where the subject naturally has them
- keep curves where appropriate, but avoid uniformly soft, inflated, circular,
  pill-shaped, chibi, kawaii, bubbly, preschool-cartoon, mascot, or toy styling
- approachable rather than jagged, aggressive, photorealistic, or mechanical
- solid, fully opaque pure white background
- black and white only; no color, gray shading, gradients, hatching, shadows,
  textures, or patterned background
- no words, letters, numbers, captions, labels, fake writing, logos, watermark,
  border, grid, panels, or split image
- keep the entire subject inside the canvas with generous white outer margin

Return one final PNG image only.
""".strip()


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return json_safe(model_dump())
    return str(value)


def response_metadata(response: Any) -> dict[str, Any]:
    return {
        "created": getattr(response, "created", None),
        "background": getattr(response, "background", None),
        "output_format": getattr(response, "output_format", None),
        "quality": getattr(response, "quality", None),
        "size": getattr(response, "size", None),
        "usage": json_safe(getattr(response, "usage", None)),
        "request_id": getattr(response, "_request_id", None),
    }


def integer_value(mapping: Any, key: str) -> int:
    if not isinstance(mapping, dict):
        return 0
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def model_is(model: str, alias: str) -> bool:
    return model == alias or model.startswith(f"{alias}-")


def estimate_cost_usd(
    model: str, size: str, quality: str, usage: Any
) -> dict[str, Any] | None:
    if not isinstance(usage, dict):
        return None

    input_details = usage.get("input_tokens_details")
    output_details = usage.get("output_tokens_details")
    text_input_tokens = integer_value(input_details, "text_tokens")
    image_input_tokens = integer_value(input_details, "image_tokens")
    if text_input_tokens == 0 and image_input_tokens == 0:
        text_input_tokens = integer_value(usage, "input_tokens")
    image_output_tokens = integer_value(output_details, "image_tokens")
    if image_output_tokens == 0:
        image_output_tokens = integer_value(usage, "output_tokens")

    if model_is(model, "gpt-image-2.5-flare") or model_is(
        model, "gpt-image-2.5-sunburst"
    ):
        rates = GPT_IMAGE_25_TOKEN_PRICES
        components = {
            "text_input": text_input_tokens
            * rates["text_input_per_million"]
            / 1_000_000,
            "image_input": image_input_tokens
            * rates["image_input_per_million"]
            / 1_000_000,
            "image_output": image_output_tokens
            * rates["image_output_per_million"]
            / 1_000_000,
        }
        basis: dict[str, Any] = {
            "type": "token_rates",
            **rates,
        }
    elif model_is(model, "gpt-image-1-mini"):
        image_output_price = GPT_IMAGE_1_MINI_OUTPUT_PRICES.get((quality, size))
        if image_output_price is None:
            return None
        rates = GPT_IMAGE_1_MINI_TOKEN_PRICES
        components = {
            "text_input": text_input_tokens
            * rates["text_input_per_million"]
            / 1_000_000,
            "image_input": image_input_tokens
            * rates["image_input_per_million"]
            / 1_000_000,
            "image_output": image_output_price,
        }
        basis = {
            "type": "input_token_rates_plus_legacy_per_image_output",
            **rates,
            "image_output_per_image": image_output_price,
        }
    else:
        return None

    rounded_components = {
        name: round(cost, 9) for name, cost in components.items()
    }
    return {
        "currency": "USD",
        "total": round(sum(components.values()), 9),
        "components": rounded_components,
        "pricing_as_of": PRICING_AS_OF,
        "processing": "standard",
        "basis": basis,
    }


def build_usage_record(
    word: str,
    references: Sequence[Path],
    run_stamp: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    usage = metadata.get("usage")
    return {
        "recorded_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "run_stamp": run_stamp,
        "word": word,
        "request_id": metadata.get("request_id"),
        "endpoint": endpoint_for(references),
        "model": MODEL,
        "size": SIZE,
        "quality": QUALITY,
        "background": BACKGROUND,
        "output_format": OUTPUT_FORMAT,
        "reference_count": len(references),
        "usage": usage,
        "estimated_cost_usd": estimate_cost_usd(MODEL, SIZE, QUALITY, usage),
    }


def append_usage_record(record: dict[str, Any]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with USAGE_LOG_PATH.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def save_usage_record_safely(record: dict[str, Any], word: str) -> None:
    try:
        append_usage_record(record)
    except OSError as error:
        print(
            f"[{word}] warning: could not append API usage log: {error}",
            file=sys.stderr,
        )


def format_usage_record(record: dict[str, Any]) -> str:
    usage = record.get("usage")
    input_tokens = integer_value(usage, "input_tokens")
    output_tokens = integer_value(usage, "output_tokens")
    total_tokens = integer_value(usage, "total_tokens")
    cost = record.get("estimated_cost_usd")
    cost_text = (
        f", estimated_cost=${cost['total']:.6f}"
        if isinstance(cost, dict) and isinstance(cost.get("total"), (int, float))
        else ""
    )
    return (
        f"usage: input={input_tokens}, output={output_tokens}, "
        f"total={total_tokens}{cost_text}"
    )


def write_log(log_path: Path, payload: dict[str, Any]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def endpoint_for(references: Sequence[Path]) -> str:
    return "/v1/images/edits" if references else "/v1/images/generations"


def error_log_payload(
    word: str,
    scene_hint: str,
    references: Sequence[Path],
    started_at: datetime,
    error: BaseException,
) -> dict[str, Any]:
    return {
        "word": word,
        "scene_hint": scene_hint,
        "started_at": started_at.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "finished_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "request": {
            "endpoint": endpoint_for(references),
            "model": MODEL,
            "size": SIZE,
            "quality": QUALITY,
            "background": BACKGROUND,
            "output_format": OUTPUT_FORMAT,
            "references": [path.name for path in references],
        },
        "status": "error",
        "error": {
            "type": type(error).__name__,
            "message": str(error),
            "status_code": getattr(error, "status_code", None),
            "request_id": getattr(error, "request_id", None),
        },
    }


def save_log_safely(log_path: Path, payload: dict[str, Any], word: str) -> None:
    try:
        write_log(log_path, payload)
    except OSError as error:
        print(f"[{word}] warning: could not write log: {error}", file=sys.stderr)


def result_for_api_error(word: str, error: BaseException, log_path: Path) -> WordResult:
    if openai is not None and isinstance(error, openai.RateLimitError):
        return WordResult(
            word,
            "rate_limit",
            f"OpenAI API rate or quota limit reached; see {log_path}",
        )
    if openai is not None and isinstance(error, openai.AuthenticationError):
        return WordResult(
            word,
            "authentication",
            f"OpenAI API authentication failed; see {log_path}",
        )
    if openai is not None and isinstance(error, openai.PermissionDeniedError):
        return WordResult(
            word,
            "permission",
            f"OpenAI API permission denied; see {log_path}",
        )
    return WordResult(word, "failed", f"OpenAI API request failed; see {log_path}")


def generate_word(
    client: Any,
    word: str,
    scene_hint: str,
    references: Sequence[Path],
    run_stamp: str,
) -> tuple[WordResult, dict[str, Any] | None]:
    output_path = OUTPUT_DIR / filename_for_word(word)
    temporary_path = output_path.with_name(
        f".{output_path.name}.{os.getpid()}.api.tmp"
    )
    log_path = LOG_DIR / f"{run_stamp}-{filename_for_word(word)[:-4]}-api-attempt-1.log"
    prompt = build_image_prompt(word, scene_hint, bool(references))
    started_at = datetime.now(KST)

    print(f"\n[{word}] API generation 1/1")
    print(f"[{word}] output: {output_path}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        request = {
            "model": MODEL,
            "prompt": prompt,
            "n": 1,
            "size": SIZE,
            "quality": QUALITY,
            "background": BACKGROUND,
            "output_format": OUTPUT_FORMAT,
        }
        if references:
            with ExitStack() as stack:
                reference_files = [
                    stack.enter_context(path.open("rb")) for path in references
                ]
                response = client.images.edit(image=reference_files, **request)
        else:
            response = client.images.generate(**request)
    except Exception as error:
        payload = error_log_payload(
            word, scene_hint, references, started_at, error
        )
        save_log_safely(log_path, payload, word)
        return result_for_api_error(word, error, log_path), None

    metadata = response_metadata(response)
    usage_record = build_usage_record(word, references, run_stamp, metadata)
    save_usage_record_safely(usage_record, word)
    print(f"[{word}] {format_usage_record(usage_record)}")

    payload = {
        "word": word,
        "scene_hint": scene_hint,
        "started_at": started_at.strftime("%Y-%m-%d %H:%M:%S KST"),
        "finished_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "request": {
            "endpoint": endpoint_for(references),
            "model": MODEL,
            "size": SIZE,
            "quality": QUALITY,
            "background": BACKGROUND,
            "output_format": OUTPUT_FORMAT,
            "references": [path.name for path in references],
        },
        "status": "response_received",
        "response": metadata,
        "estimated_cost_usd": usage_record["estimated_cost_usd"],
    }

    try:
        data = getattr(response, "data", None)
        if not data or len(data) != 1:
            raise ValueError("API response did not contain exactly one image")
        encoded = getattr(data[0], "b64_json", None)
        if not isinstance(encoded, str) or not encoded:
            raise ValueError("API response did not contain base64 image data")
        image_bytes = base64.b64decode(encoded, validate=True)
        temporary_path.write_bytes(image_bytes)
        flatten_png_to_white(temporary_path)
        validation = validate_png(temporary_path)
        replace_with_retries(temporary_path, output_path)
    except (OSError, ValueError, RuntimeError, binascii.Error) as error:
        payload["status"] = "save_or_validation_error"
        payload["error"] = {
            "type": type(error).__name__,
            "message": str(error),
        }
        save_log_safely(log_path, payload, word)
        return (
            WordResult(
                word,
                "failed",
                f"could not save or validate API image: {error}; see {log_path}",
            ),
            usage_record,
        )
    finally:
        if temporary_path.exists():
            temporary_path.unlink()

    payload["status"] = "generated" if validation.ok else "validation_failed"
    payload["validation"] = json_safe(validation)
    save_log_safely(log_path, payload, word)

    if validation.ok:
        return (
            WordResult(
                word,
                "generated",
                f"{validation.message}; log: {log_path}",
            ),
            usage_record,
        )

    return (
        WordResult(
            word,
            "failed",
            (
                f"{validation.message}; generated PNG was kept for manual review and "
                f"the scene hint was retained; see {log_path}"
            ),
        ),
        usage_record,
    )


def print_summary(
    results: Sequence[WordResult], usage_records: Sequence[dict[str, Any]]
) -> None:
    print("\nSummary")
    print("-" * 72)
    for result in results:
        print(f"{result.word:<16} {result.status:<14} {result.message}")
    generated = sum(result.status == "generated" for result in results)
    failed = sum(result.status == "failed" for result in results)
    stopped = sum(result.status in STOP_STATUSES for result in results)
    print("-" * 72)
    print(f"generated={generated}, failed={failed}, stopped={stopped}")
    if usage_records:
        input_tokens = sum(
            integer_value(record.get("usage"), "input_tokens")
            for record in usage_records
        )
        output_tokens = sum(
            integer_value(record.get("usage"), "output_tokens")
            for record in usage_records
        )
        total_tokens = sum(
            integer_value(record.get("usage"), "total_tokens")
            for record in usage_records
        )
        costs = [
            cost["total"]
            for record in usage_records
            if isinstance((cost := record.get("estimated_cost_usd")), dict)
            and isinstance(cost.get("total"), (int, float))
        ]
        cost_text = (
            f", estimated_cost=${sum(costs):.6f}"
            if len(costs) == len(usage_records)
            else ""
        )
        print(
            f"api_usage: calls={len(usage_records)}, input={input_tokens}, "
            f"output={output_tokens}, total={total_tokens}{cost_text}"
        )
        print(f"api_usage_log={USAGE_LOG_PATH}")
    print(f"finished_at={datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S KST')}")


def main() -> int:
    stdout_reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(stdout_reconfigure):
        stdout_reconfigure(encoding="utf-8", errors="replace")
    stderr_reconfigure = getattr(sys.stderr, "reconfigure", None)
    if callable(stderr_reconfigure):
        stderr_reconfigure(encoding="utf-8", errors="replace")

    if len(sys.argv) != 1:
        print("usage: python gen_img_with_api.py", file=sys.stderr)
        return 2
    if openai is None:
        print(
            "error: OpenAI SDK is required: python -m pip install openai",
            file=sys.stderr,
        )
        return 2
    if load_dotenv is None:
        print(
            "error: python-dotenv is required: "
            "python -m pip install python-dotenv",
            file=sys.stderr,
        )
        return 2

    had_environment_key = bool(os.environ.get("OPENAI_API_KEY", "").strip())
    load_dotenv(dotenv_path=SECRETS_PATH, override=False)
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        print(
            f"error: OPENAI_API_KEY is not set; add it to {SECRETS_PATH}",
            file=sys.stderr,
        )
        return 2

    try:
        _reasoning_effort, scene_hints = load_scene_hints()
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if not scene_hints:
        print(f"scene hints: {SCENE_HINTS_PATH}")
        print("nothing to generate: scene_hints is empty")
        return 0

    if USE_REFERENCE_IMAGES:
        try:
            references = validate_references()
        except (OSError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
    else:
        references = ()

    client = openai.OpenAI(
        api_key=api_key,
        max_retries=0,
        timeout=TIMEOUT_SECONDS,
    )

    print(f"project: {PROJECT_DIR}")
    print(f"scene hints: {SCENE_HINTS_PATH}")
    print(
        "API key source: "
        + (
            "OPENAI_API_KEY environment variable"
            if had_environment_key
            else str(SECRETS_PATH)
        )
    )
    print(f"model: {MODEL}")
    print(f"size: {SIZE}")
    print(f"quality: {QUALITY}")
    if references:
        print(f"references: {', '.join(path.name for path in references)}")
    else:
        print("references: disabled (low-cost text-to-image mode)")
    print(f"words: {', '.join(scene_hints)}")
    print("generate one independent PNG per scene hint using the OpenAI Images API")

    run_stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    results: list[WordResult] = []
    usage_records: list[dict[str, Any]] = []
    for word, scene_hint in scene_hints.items():
        checkpoint_failed = False
        result, usage_record = generate_word(
            client, word, scene_hint, references, run_stamp
        )
        if usage_record is not None:
            usage_records.append(usage_record)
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
        if result.status in STOP_STATUSES or checkpoint_failed:
            break

    print_summary(results, usage_records)
    return 1 if any(result.status != "generated" for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
