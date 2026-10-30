# word_image_gen

영단어 장면 설명 생성과 흑백 선화 PNG 생성을 분리한 두 단계 파이프라인입니다.

## 실행

두 스크립트는 명령행 단어나 옵션을 받지 않으며 서로 독립적으로 실행됩니다.

```bash
python gen_hints_with_codex.py
python gen_img_with_codex.py
python gen_img_with_api.py
```

대기 후 이미지 생성 진행.(1시간후, 2시간후, 3시간후, 4시간후)
```bash
timeout /t 3600 /nobreak && python gen_img_with_codex.py
timeout /t 7200 /nobreak && python gen_img_with_codex.py
timeout /t 10800 /nobreak && python gen_img_with_codex.py
timeout /t 14400 /nobreak && python gen_img_with_codex.py
```

5시간후 대기 후 이미지 생성 진행.
```bash
timeout /t 18000 /nobreak && python gen_img_with_codex.py
```
10시간후 대기 후 이미지 생성 진행.
```bash
timeout /t 36000 /nobreak && python gen_img_with_codex.py
```

첫 번째 명령은 `words.txt`로 `scene_hints.json`만 만듭니다. 두 번째 명령은
`scene_hints.json`만 읽어 `new/*.png`를 만듭니다. 따라서 이미지를 확인한 뒤 JSON의
장면 설명이나 추론 수준을 직접 수정하고 이미지 생성만 다시 실행할 수 있습니다.

## 개발 환경 설정

`Makefile`로 가상환경 생성과 실행을 처리합니다. VS Code에 Makefile 실행 버튼
확장(`nvms.makefile-buttons-improved`)을 설치하면 타깃 줄 위의 버튼으로 바로 실행할
수 있습니다.

```bash
make install      # .venv 생성 + requirements.txt 설치
make hints        # gen_hints_with_codex.py 실행
make images       # gen_img_with_codex.py 실행
make api-images   # OpenAI Images API로 gen_img_with_api.py 실행
make delayed-images "2026-10-13 00:06:21" # 해당 KST 시각에 이미지 생성
make freeze       # 설치된 패키지를 requirements.txt에 기록
make clean        # __pycache__ 정리
make clean-venv   # .venv 삭제
make reset        # .venv 삭제 후 재설치
```

`delayed-images`의 시각은 `YYYY-MM-DD HH:MM:SS` 형식의 한국 시간(KST)입니다.
이미 지난 시각이나 잘못된 형식을 입력하면 이미지 생성을 시작하지 않고 종료합니다.
대기를 취소하려면 `Ctrl+C`를 누릅니다.

Python 버전은 `Makefile` 상단의 `PY_VERSION`에서 지정합니다(기본 3.13). Windows에서는
`py -3.13`, 그 외 환경에서는 `python3.13`으로 가상환경을 만듭니다. 모든 타깃이
`.venv` 안의 Python을 직접 호출하므로 별도 activate가 필요하지 않습니다.

VS Code에서 이 폴더를 열면 `.venv`가 자동으로 인터프리터로 선택됩니다.

## 디버깅

중단점은 **디버거가 실행하거나 연결된 프로세스**에서만 멈춥니다. `make images`처럼
터미널에서 그냥 실행하면 멈추지 않습니다. 두 가지 방법이 있습니다.

### 1. 파일을 직접 실행 (launch)

간단한 디버깅에 적합합니다. 두 스크립트는 명령행 인자를 받지 않으므로 추가 설정이
필요 없습니다.

1. 디버깅할 `.py` 파일을 연다
2. 줄 번호 왼쪽을 클릭해 중단점을 찍는다(F9)
3. F5 → `Python Debugger` → `Python File`

이 방식은 **현재 활성화된 에디터의 파일**을 실행합니다.

### 2. make 실행에 연결 (attach)

make가 설정하는 환경 그대로 디버깅할 때 사용합니다.

```bash
make debug-hints    # 디버거 연결을 기다리며 gen_hints_with_codex.py 실행
make debug-images   # 디버거 연결을 기다리며 gen_img_with_codex.py 실행
```

`--wait-for-client` 옵션 때문에 디버거가 붙을 때까지 스크립트는 시작되지 않습니다.
VS Code에서 아래 구성을 실행해 연결합니다.

```json
{
  "name": "디버거 연결 (포트 5678)",
  "type": "debugpy",
  "request": "attach",
  "connect": { "host": "localhost", "port": 5678 }
}
```

이 구성은 경로에 의존하지 않으므로 프로젝트마다 `.vscode/launch.json`을 만드는 대신
VS Code 사용자 설정(프로필)의 `launch` 항목에 한 번만 넣어 두고 재사용할 수 있습니다.

연결 방식은 **활성 에디터와 무관**하며, 실행 및 디버그 패널(Ctrl+Shift+D)의
드롭다운에서 선택된 구성이 F5로 실행됩니다. 포트는 `Makefile`의 `DEBUG_PORT`에서
바꿀 수 있고, 여러 프로젝트를 동시에 디버깅할 때는 포트를 다르게 지정합니다.

디버깅용 `debugpy`는 `requirements.txt`에 포함하지 않으며 `make debugpy`로 설치합니다.
`make debug-*` 타깃이 자동으로 설치를 먼저 수행합니다.

## 1단계: 장면 설명 생성

`gen_hints_with_codex.py`는 다음 순서로 동작합니다.

1. `words.txt`를 읽고 중복·잘못된 단어·파일명 충돌을 검사합니다.
2. 한 번의 비대화형 Codex 실행으로 모든 단어의 구체적인 장면 설명을 생성합니다.
3. 구조화된 JSON 응답의 키와 값을 검사합니다.
4. 추론 설정과 검증된 전체 결과만 `scene_hints.json`에 원자적으로 저장합니다.

`words.txt`에는 단어를 한 줄에 하나씩 적습니다. 빈 줄과 `#`으로 시작하는 주석을
무시하며, 쉼표로 여러 단어를 적는 형식도 허용합니다.

```text
native
becoming
absolutely
```

`scene_hints.json` 생성에 실패하면 기존 파일을 교체하지 않습니다. 이 스크립트는
이미지를 생성하거나 `new/`를 수정하지 않습니다.

## scene_hints.json 형식

```json
{
  "reasoning_effort": "medium",
  "scene_hints": {
    "available": "A passenger reaches toward the only empty seat on a crowded bus."
  }
}
```

`reasoning_effort`는 힌트 생성과 이미지 생성 Codex 작업에 공통 적용됩니다. 사용할 수
있는 값은 `none`, `low`, `medium`, `high`, `xhigh`, `max`이며 기본값은 `medium`입니다.
가장 빠르게 실행하려면 `none`, 가장 깊게 추론하게 하려면 `max`를 사용합니다.
기존 JSON의 값을 바꾸고 `gen_hints_with_codex.py`를 실행하면 해당 설정을 보존해
힌트를 다시 만들고, `gen_img_with_codex.py`를 실행하면 해당 설정으로 그림을 만듭니다.

## 2단계: 이미지 생성

`gen_img_with_codex.py`는 `words.txt`를 읽지 않습니다. `scene_hints.json` 안의
`scene_hints` 객체에서 키를 단어 목록으로, 값을 장면 지시로 사용합니다. 파일을 실행할
때마다 JSON을 새로 읽으므로 이미지 결과를 보고 장면 문장을 고친 뒤 곧바로 다시
생성할 수 있습니다.

각 단어마다 별도의 Codex 작업을 순차 실행하며 `new/<word>.png`를 만듭니다.
이미지 생성 도구는 단어마다 정확히 한 번만 호출하며 자동 재생성이나 변형·편집을
요청하지 않습니다. 생성 후 후처리 또는 검증이 실패해도 생성된 PNG는 수동 확인을 위해
그대로 두고, 해당 단어 키도 `scene_hints.json`에 남깁니다.
각 PNG가 생성·후처리·검증까지 성공하면 해당 단어 키를 `scene_hints.json`에서 즉시
원자적으로 제거합니다. 따라서 실행이 중간에 멈춰도 다음 실행에서는 남은 단어만 처리하며,
모든 단어가 완료된 뒤의 빈 `scene_hints` 객체는 정상 상태입니다.

- `ref/abandon.png`, `ref/able.png`, `ref/operations.png`를 스타일 참고로 사용
- 최소한의 또렷한 검은 선, 완전히 불투명한 흰색 배경, 충분한 흰 여백
- 자연스러운 비율과 절제된 직선·각진 윤곽을 섞은 살짝 샤프한 형태
- 치비·카와이·버블·마스코트·장난감풍처럼 과도하게 둥근 형태는 사용하지 않음
- 색상·회색 음영·그라데이션·그림자·텍스처 없음
- 글자·숫자·라벨·로고·워터마크·격자·분할 패널 없음
- 기존 정상 PNG도 저장된 장면 지시를 반영하도록 다시 생성

생성 결과가 이미 투명도 정보 없는 RGB PNG라면 파일을 다시 저장하지 않습니다.
알파 채널이나 투명도 정보가 있을 때만 Pillow로 순백색 위에 합성한 RGB PNG로
저장합니다. 이후 무결성, 최소 크기, 불투명 형식, 흰 여백, 눈에 띄는 색상을
검사합니다. Codex 실행 자체가 실패하거나 제한 시간에 걸리면 이전 PNG를 복원하고,
생성은 성공했지만 후처리·검증이 실패하면 새 PNG를 남긴 채 다음 단어를 처리합니다.
Codex 출력에서 `usage_limit_reached`(또는 기존 사용량 제한 문구)를 감지하면 현재
작업을 즉시 중단하고 이후 단어도 실행하지 않습니다. 응답에 `resets_at`이 있으면
Unix 시각을 한국 시간(KST)으로 변환해 콘솔과 로그에 해제 예정 시각을 표시합니다.

## 요구 사항

- Python 3.10 이상
- Pillow
- 로그인된 Codex CLI 또는 Codex Desktop 앱
- Codex에서 imagegen 스킬과 내장 이미지 생성 도구를 사용할 수 있는 환경

두 스크립트는 먼저 `PATH`에서 `codex`를 찾고, 없으면 Windows의 Codex Desktop
설치 폴더(`%LOCALAPPDATA%\\OpenAI\\Codex\\bin`)를 자동으로 탐색합니다. Codex에는
완성된 프롬프트를 자동으로 전달하므로 실행 중 사용자가 추가 내용을 입력할 필요가
없습니다.

시도별 기록은 `logs/`에 저장됩니다. Git 작업은 사용자가 직접 관리하며, 스크립트와
하위 Codex 작업은 Git 명령을 실행하지 않습니다.

## OpenAI Images API로 이미지 생성

`gen_img_with_api.py`는 Codex 사용량 제한 대신 별도 과금되는 OpenAI Images API를
사용합니다. API 키는 사용자 홈의 `C:\Users\wogud\.secrets\openai.env`에 저장합니다.

```powershell
make install
notepad C:\Users\wogud\.secrets\openai.env
make api-images
```

`openai.env`에는 아래처럼 키를 한 줄로 입력합니다.

```dotenv
OPENAI_API_KEY=발급받은_API_키
```

기본 설정은 `gpt-image-2.5-flare`, `1024x1024`, `low` 품질입니다. 앞서 계산한 저비용
텍스트-이미지 요금에 맞추기 위해 참고 PNG 전송은 기본적으로 끕니다. 참고 이미지를
스타일 입력으로 사용하려면 `gen_img_with_api.py`의 `USE_REFERENCE_IMAGES`를 `True`로
바꿀 수 있지만, 세 이미지의 입력 토큰 요금이 매 호출에 추가됩니다.

API 응답마다 모델, 크기, 품질, 배경, 입력·출력 토큰 및 추정 비용을
`logs/api-usage.jsonl`에 즉시 한 줄씩 추가합니다. 이미지 저장이나 검증이 나중에
실패해도 이미 소비된 API 사용량은 이 파일에 남습니다. 단어별 상세 로그에도 같은
`usage`와 추정 비용이 기록되고, 실행 마지막에는 해당 실행의 합계가 출력됩니다.
추정 비용은 코드에 명시된 `2026-10-24` 표준 처리 단가를 사용하므로 공식 요금이
바뀌면 단가 상수도 갱신해야 합니다.

키 파일은 프로젝트 밖에 있으며 API 키는 로그에 기록하지 않습니다. 운영체제 환경 변수
`OPENAI_API_KEY`가 이미 설정되어 있으면 그 값을 파일보다 우선합니다. 단어별 API 호출은
한 번만 하며 SDK 자동 재시도도 끕니다. 성공한 PNG만 `scene_hints.json`에서 즉시
제거하므로 중간에 중단되면 같은 명령으로 남은 단어부터 이어서 실행할 수 있습니다.
