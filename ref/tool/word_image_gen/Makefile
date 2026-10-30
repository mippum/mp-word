# word_image_gen - 환경 세팅 / 실행
#
#   make install   : 가상환경 생성 + 패키지 설치
#   make hints     : words.txt -> scene_hints.json
#   make images     : scene_hints.json -> new/*.png (Codex)
#   make api-images : scene_hints.json -> new/*.png (OpenAI Images API)
#
VENV_DIR = .venv
PY_VERSION = 3.13
DEBUG_PORT = 5678

ifeq ($(OS),Windows_NT)
	SCRIPTS := $(VENV_DIR)\Scripts
	ORIGIN_PYTHON := py -$(PY_VERSION)
	PYTHON := $(SCRIPTS)\python.exe
	VENV_MARKER := $(VENV_DIR)\pyvenv.cfg
	RM_VENV := if exist "$(VENV_DIR)" rmdir /s /q "$(VENV_DIR)"
	RM_CACHE := for /d /r . %%d in (__pycache__) do @if exist "%%d" rmdir /s /q "%%d"
else
	SCRIPTS := $(VENV_DIR)/bin
	ORIGIN_PYTHON := python$(PY_VERSION)
	PYTHON := $(SCRIPTS)/python
	VENV_MARKER := $(VENV_DIR)/pyvenv.cfg
	RM_VENV := rm -rf $(VENV_DIR)
	RM_CACHE := find . -type d -name "__pycache__" -exec rm -rf {} +
endif

PIP := $(PYTHON) -m pip

.PHONY: help venv install freeze hints images api-images delayed-images debugpy debug-hints debug-images clean clean-venv reset

# Allow: make delayed-images "2026-10-13 00:06:21"
# GNU Make exposes command-line goals as whitespace-separated text, so rebuild
# the quoted date/time from every goal except delayed-images.  The pattern rule
# consumes the date/time argument as a no-op goal after delayed-images finishes.
ifneq ($(filter delayed-images,$(MAKECMDGOALS)),)
DELAYED_AT := $(strip $(filter-out delayed-images,$(MAKECMDGOALS)))
20%: ;
endif

help:
	@echo make venv         - create virtualenv (Python $(PY_VERSION))
	@echo make install      - venv + install requirements.txt
	@echo make freeze       - write installed packages to requirements.txt
	@echo make hints        - run gen_hints_with_codex.py
	@echo make images       - run gen_img_with_codex.py
	@echo make api-images   - run gen_img_with_api.py using user-home/.secrets/openai.env
	@echo make delayed-images "YYYY-MM-DD HH:MM:SS" - run images at that KST time
	@echo make debug-hints  - run gen_hints_with_codex.py and wait for VS Code debugger
	@echo make debug-images - run gen_img_with_codex.py and wait for VS Code debugger
	@echo make clean        - remove __pycache__
	@echo make clean-venv   - remove .venv
	@echo make reset        - clean-venv + install

venv: $(VENV_MARKER)

$(VENV_MARKER):
	$(ORIGIN_PYTHON) -m venv $(VENV_DIR)
	$(PIP) install --upgrade pip

install: venv
	$(PIP) install -r requirements.txt

freeze: venv
	$(PIP) freeze > requirements.txt

hints: venv
	$(PYTHON) gen_hints_with_codex.py

images: venv
	$(PYTHON) gen_img_with_codex.py

api-images: venv
	$(PYTHON) gen_img_with_api.py

delayed-images:
ifeq ($(OS),Windows_NT)
	@powershell -NoProfile -Command "$$ErrorActionPreference = 'Stop'; $$text = '$(DELAYED_AT)'; try { $$local = [DateTime]::ParseExact($$text, 'yyyy-MM-dd HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None) } catch { Write-Error 'usage: make delayed-images \\"YYYY-MM-DD HH:MM:SS\\"'; exit 2 }; $$target = [DateTimeOffset]::new($$local, [TimeSpan]::FromHours(9)); $$remaining = $$target - [DateTimeOffset]::UtcNow; if ($$remaining.TotalSeconds -le 0) { Write-Error ('target time has already passed: ' + $$target.ToString('yyyy-MM-dd HH:mm:ss') + ' KST'); exit 2 }; Write-Host ('Waiting until ' + $$target.ToString('yyyy-MM-dd HH:mm:ss') + ' KST'); while (($$remaining = $$target - [DateTimeOffset]::UtcNow).TotalSeconds -gt 0) { Start-Sleep -Seconds ([Math]::Min([Math]::Ceiling($$remaining.TotalSeconds), 60)) }"
	$(MAKE) images
else
	@echo 'delayed-images currently supports Windows only.' >&2
	@exit 2
endif

d5h-images: venv
	timeout /t 18000 /nobreak && $(PYTHON) gen_img_with_codex.py

d10h-images: venv
	timeout /t 36000 /nobreak && $(PYTHON) gen_img_with_codex.py

d15h-images: venv
	timeout /t 54000 /nobreak && $(PYTHON) gen_img_with_codex.py

d20h-images: venv
	timeout /t 72000 /nobreak && $(PYTHON) gen_img_with_codex.py

# 디버깅: 아래 타깃 실행 후 VS Code에서 "디버거 연결 (포트 $(DEBUG_PORT))" 실행
debugpy: venv
	$(PIP) install debugpy

debug-hints: debugpy
	$(PYTHON) -m debugpy --listen $(DEBUG_PORT) --wait-for-client gen_hints_with_codex.py

debug-images: debugpy
	$(PYTHON) -m debugpy --listen $(DEBUG_PORT) --wait-for-client gen_img_with_codex.py

clean:
	$(RM_CACHE)

clean-venv:
	$(RM_VENV)

reset: clean-venv install
