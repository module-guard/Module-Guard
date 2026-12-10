# Azure AI Foundry 모델 연결 (gpt-oss-120b)

AI 하네스(`app/ai/harness.py`)가 Azure AI Foundry에 배포한 모델을 OpenAI 호환 v1 Responses API로 호출할 수 있게 한다. 하네스 로직과 분석 실행 API의 차단 상태는 바꾸지 않았다. 실제 분석 POST는 계속 비활성이고, 이 설정은 Provider와 Smoke Test에만 적용된다.

## 1. 모델 배포와 키 확인 (Azure Portal / Foundry)

1. [Foundry 포털](https://ai.azure.com)에서 Foundry 리소스(프로젝트)를 만들거나 기존 것을 연다.
2. 모델 카탈로그에서 게시자가 OpenAI이고 "Azure에서 직접"인 `gpt-oss-120b`를 선택해 배포 → 사용자 지정 설정으로 배포한다. 배포 이름 `gpt-oss-120b`, 배포 유형은 글로벌 표준(토큰 단위 과금)이다. Hugging Face·Fireworks 게시자 항목은 다른 배포 방식이다. Azure for Students 구독은 허용 지역이 제한되어 East US 2는 `RequestDisallowedByAzure`로 거부되었고, Korea Central 리소스에서 글로벌 표준 배포가 가능했다(2026-12-09).
3. 배포 상세 또는 리소스의 "키 및 엔드포인트"에서 다음 두 값을 확인한다.
   - 엔드포인트: `https://<리소스>.openai.azure.com` 또는 `https://<리소스>.services.ai.azure.com`
   - 키: KEY 1 또는 KEY 2

`.../api/projects/<프로젝트>` 형태의 프로젝트 엔드포인트가 아니라 리소스 엔드포인트를 쓴다. 코드는 여기에 `/openai/v1`을 붙인다.

## 2. 환경변수

| 이름 | 값 |
| --- | --- |
| `LLM_PROVIDER` | `azure` (없으면 기존대로 `openai`) |
| `AZURE_AI_FOUNDRY_ENDPOINT` | 리소스 엔드포인트 |
| `AZURE_AI_FOUNDRY_API_KEY` | 키 |
| `AZURE_AI_FOUNDRY_MODEL` | 배포 이름 (예: `gpt-oss-120b`) |

로컬에서는 `backend/.env`(커밋 금지) 또는 셸 환경변수에, 서버에서는 App Service 환경변수에 넣는다. 프로세스 환경변수가 `.env`보다 우선한다. 엔드포인트는 `https`이고 호스트가 `*.openai.azure.com`, `*.services.ai.azure.com`, `*.cognitiveservices.azure.com` 중 하나여야 하며, 그 밖의 주소로는 키를 보내지 않는다.

## 3. 연결 테스트 (실제 호출, 비용 발생)

`backend`에서 실행한다. 하네스의 스냅샷 저장은 Linux 전용 기능(`os.O_NOFOLLOW`)을 쓰므로 Windows에서는 `--ping`만 직접 실행되고, 하네스 전체 실행은 Docker로 한다.

```sh
docker build -t module-guard-api:ai-test .
docker run --rm --env-file .env -e PYTHONPATH=/app module-guard-api:ai-test python scripts/ai_smoke.py --confirm-paid
```

Linux·macOS에서는 다음처럼 직접 실행한다(`PYTHONPATH=.` 필요).

```sh
# 1) 짧은 요청 1회: 응답 수신만 확인
python scripts/ai_smoke.py --confirm-paid --ping

# 2) 합성 Terraform 데이터로 하네스 전체 실행(그래프 도구 호출 → 구조화 보고서 → 근거 검증)
python scripts/ai_smoke.py --confirm-paid
```

추론 모델은 출력 토큰 일부를 추론에 쓰므로 응답이 완료되지 않으면 한도를 늘려 다시 실행한다.

```sh
python scripts/ai_smoke.py --confirm-paid --max-output-tokens 2000 --max-total-tokens 12000
```

실패 시 HTTP 상태코드만 출력하고 응답 본문은 출력하지 않는다. 401은 키, 404는 엔드포인트나 배포 이름, 400은 모델이 요청 옵션(함수 도구, structured outputs)을 받지 않는 경우를 먼저 확인한다.

## 4. 구현 메모

- `OpenAIConfig.from_env()`가 `LLM_PROVIDER`로 Provider를 고른다. Azure는 `api-key` 헤더로 `https://<리소스>/openai/v1/responses`를 호출하고, 요청 본문의 `model`에는 배포 이름이 들어간다.
- Azure v1 엔드포인트는 `/responses/input_tokens`를 제공하지 않는다(404). 그래서 Azure에서는 생성 요청 전에 직렬화한 요청의 UTF-8 바이트 수에 여유분 1024를 더한 값을 입력 토큰 상한 추정치로 쓴다. 토큰 하나는 최소 1바이트이므로 보통 실제보다 크게 잡히지만, 모델의 내부 프롬프트 형식에 따라 달라질 수 있는 추정치다. 실제 사용량은 응답의 `usage`로 집계한다.
- 응답 형식은 OpenAI Responses와 같으므로 `harness.py`는 수정하지 않았다.
- Azure의 gpt-oss-120b는 json_schema 출력 형식과 함수 도구가 한 요청에 같이 있으면 `tool_choice: required`를 줘도 도구를 부르지 않고 바로 보고서를 쓴다(2026-12-09 실측). 하네스는 그래프 탐색 없는 보고서를 거부하므로, Azure Provider는 대화에 도구 결과가 아직 없는 첫 요청에서만 출력 형식을 빼고 `tool_choice: required`를 보낸다. 도구 결과가 생긴 뒤의 요청은 하네스의 스키마를 그대로 쓴다. 호출자가 `tool_choice`를 직접 주면 바꾸지 않는다.
- 예산 원장(`ai_budget.py`)의 가격표에는 gpt-oss-120b가 없고, OCI 이그레스 게이트웨이는 `api.openai.com`만 허용한다. 두 경로는 실제 분석 실행을 켤 때 별도로 다룬다.
