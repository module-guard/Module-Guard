# AI 분석 엔진 (독립 구현)

> 이 문서의 `0014`–`0024` 표기는 기존 AI 개발 계보의 이력입니다. 전체 통합
> 계보는 main의 `0014_allowblock` 이후 `ai48_unified_01` 하나를 사용합니다.
> 기존 AI DB는 자동 이전하지 않으며, 지원 범위와 사전 검사는
> [통합 마이그레이션 문서](ai-unified-migration.md)를 따릅니다.

검사 상세에서 AI 이력을 조회할 수 있습니다. 분석 실행은 명시적으로 주입된 Mock Provider를 사용하는 테스트·개발 앱에서만 가능합니다. 실제 OpenAI 실행은 아직 서비스에 연결되지 않았습니다. 반환된 VERIFIED는 근거 참조 확인이며 취약점 확정이 아닙니다. 모델이 제시한 설명은 추론입니다.

## 설정 및 테스트

Python 3.12 가상환경에서 `pip install -e '.[test]'`를 실행합니다. 셸 또는 서버의 안전한 비밀 관리 설정에서 다음 변수를 지정합니다. 저장소에 키를 기록하지 마세요.

```sh
export OPENAI_API_KEY='<발급받은 키>'
export LLM_MODEL='<Responses API와 structured outputs를 지원하는 모델 ID>'
```

키가 없어도 `pytest -q tests/test_ai_harness.py`로 Mock 테스트를 실행할 수 있습니다. 아래 명령은 합성 데이터로 실제 API를 호출하며 비용이 발생합니다.

```sh
cd backend
python scripts/ai_smoke.py --confirm-paid
```

출력은 도구 호출 목록과 토큰 합계, 참조 검증을 통과한 위험 수를 보여줍니다. 모델이 검증 가능한 위험을 제시하지 않으면 실패로 표시합니다. 실패는 모델 오류 외에도 합성 입력의 한계 때문일 수 있습니다. 프로젝트 사용량과 과금은 OpenAI 대시보드에서 확인하세요.

이 Smoke Test는 합성 사례만 사용하며 DB 저장이나 실제 모듈 접근을 검증하지 않습니다. 전체 분석의 비용 상한과 요청별 비용 추정, 실제 모델 정확도 평가는 아직 구현되지 않았습니다. 외부 서비스로 전달되는 그래프 식별자와 경로는 민감할 수 있으므로 배포 전 데이터 전송 정책을 검토해야 합니다. 소스 본문이나 주석은 도구로 제공하지 않습니다.

## 서비스 연결 상태

`app.ai.storage`의 이력 테이블은 마이그레이션 0014로 생성합니다. `app.api.routes.ai_analysis`의 GET 라우터와 검사 상세의 이력 패널이 연결되어 있습니다. POST는 Mock Provider를 명시적으로 주입한 테스트·개발 앱에서만 작업을 만들고, 그 외에는 503을 반환합니다. 캐시 키는 호출자가 제공한 그래프·탐지 전체와 사용자, 검사, 소스, 모델 및 버전 조건을 포함합니다. 호출자는 재사용 전 최신 검사 권한을 다시 확인해야 합니다. 키 생성과 실행 사이 입력 변경을 막는 트랜잭션과 동시 요청 제어도 통합 시 필요합니다.

운영 배포 전 DB 담당자는 테이블 계약과 수명주기를 검토해야 합니다. API 담당자는 내구성 있는 작업 큐, 원자적 사용자별 할당량과 비용 예산, 실패 복구 및 단계별 이벤트를 구현해야 합니다. 프론트 담당자는 분석 실행 동작을 연결해야 합니다. 이 패널의 경로 표시는 텍스트이며 기존 그래프 UI 연동은 아직 없습니다.

`OpenAIConfig.from_env()`는 현재 작업 디렉터리의 `.env`에서 위 두 값을 읽으며, 동일 이름의 프로세스 환경변수가 있으면 그 값을 우선합니다. 따라서 위 Smoke Test를 `backend` 디렉터리에서 실행한다면 `backend/.env`에 설정할 수 있습니다. 이 설정은 독립 엔진과 Smoke Test를 위한 것이며 아직 비활성화된 분석 실행 API를 활성화하지 않습니다.

Provider는 명시적 HTTP 429만 제한적으로 재시도합니다. 타임아웃, 네트워크 오류 및 5xx는 원격에서 이미 과금된 요청일 수 있으므로 자동 재시도하지 않습니다. 이 정책은 작업 단위 멱등성이나 전체 비용 상한을 보장하지 않으며, 실제 모델의 분석 실행 POST는 계속 비활성화되어 있습니다. Checkov 탐지가 같은 검사에 있더라도 해당 탐지의 리소스 주소가 제시된 경로에 없으면 근거가 확인되지 않은 것으로 처리합니다.

## 명시적 Mock 작업 실행 (테스트·개발 전용)

`create_app(..., ai_mock_provider_factory=...)`에 신뢰할 수 있는 Mock Provider 팩토리를 명시적으로 주입한 테스트·개발 앱에서만 POST가 작업을 만듭니다. 운영 설정에서는 이 주입을 거부하며, 주입이 없거나 API 키만 설정한 경우 Mock으로 자동 전환하지 않습니다. 응답 예: `{"id":"<UUID>","status":"RUNNING","mode":"MOCK"}`. 결과의 `provider`와 `analysis_mode`도 Mock임을 표시합니다. 이 주입은 코드 기반 테스트용이며 환경변수만으로 Mock 서버를 켜는 기능은 없습니다.

Mock Worker는 프로세스당 하나의 작업을 처리하며 DB 부분 고유 인덱스로 같은 사용자의 동시 Mock 작업을 거부합니다. 실행 오류는 원문을 기록하지 않고 실패 상태로 저장합니다. 단일 프로세스 복구 설정에서 앱 시작 시 남아 있는 미완료 Mock 작업은 재실행하지 않고 실패 처리합니다. 이 복구 설정은 동일 DB에 다른 작업 프로세스가 없을 때만 사용해야 합니다. 이 작업자는 내구성 있는 큐가 아니고 Mock Provider가 응답하지 않는 경우 스레드를 강제 종료할 수 없습니다. 실제 모델용 할당량, 비용 예산 예약·정산, 취소 및 멱등성은 구현되지 않았으며 실제 OpenAI 실행은 계속 비활성화되어 있습니다.

OpenAI Provider는 각 Responses 호출 전에 입력 토큰 수를 확인하고 설정된 입력·출력 토큰 제한을 초과하면 생성 호출을 보내지 않습니다. 자세한 API 계약은 [OpenAI 토큰 계산 문서](https://developers.openai.com/api/docs/guides/token-counting)를 참고하세요. 이 검사는 호출별 제한이며, 여러 호출의 금액을 DB에 예약하거나 과금을 정산하지 않습니다. 토큰 계산 서비스의 오류나 알 수 없는 응답은 실패 처리합니다. 실제 LLM API에는 아직 연결하지 않았으며 요청별 비용 상한을 보장한다고 해석해서는 안 됩니다.

## 예산 원장 (실행 경로 미연결)

마이그레이션 0016은 사용자별 `ai_budget_accounts`와 기존 AI 실행 ID에 연결된 `ai_budget_reservations`를 생성합니다. 금액 단위는 정수 마이크로달러(USD의 100만 분의 1)입니다. 현재 `AIBudgetService`는 서비스 계층 전용이며 인증된 HTTP 조회나 Worker·Provider에 연결되지 않습니다. 실제 분석 POST는 여전히 차단됩니다.

허용된 가격표는 `gpt-5-mini-2025-08-07`의 일반 텍스트 요청에 한정됩니다. 2026-11-19에 확인한 [OpenAI 모델 문서](https://developers.openai.com/api/docs/models/gpt-5-mini)의 입력 백만 토큰당 $0.25, 출력 백만 토큰당 $2.00을 적용하고 캐시 할인은 적용하지 않습니다. 해당 스냅샷은 서비스 종료 예정이므로 2026-12-10 이후 신규 예약을 거부합니다. 별도 도구 수수료, 우선 처리, 지역별 할증, 가격 변경 등은 반영하지 않으므로 이 금액은 추정치이며 실제 청구의 절대 상한이 아닙니다. 이런 조건이 발생할 수 있는 실제 요청에는 이 가격표만으로 실행을 허용하면 안 됩니다.

관리자가 계정을 만들 때 예산과 요청 수·동시 작업 한도를 지정합니다. 한도는 별도의 시간 창 없이 계정 생애 전체에 적용되고 자동 초기화되지 않습니다. 예약의 입력·출력 한도는 단일 모델 호출이 아닌 **전체 작업에 대한 누적 한도**로 해석하며, 향후 실행 계층은 모든 호출에 이를 강제해야 합니다. 같은 사용자와 요청 키 또는 같은 실행 ID의 두 번째 예약은 거부됩니다. 예약과 계정 카운터 증가는 하나의 DB 트랜잭션입니다.

원격 호출 전에 `mark_dispatched`를 커밋해야 하며, 전송 가능성이 생긴 뒤에는 `NOT_SENT` 환불이 거부됩니다. 확인된 총 사용량은 `KNOWN`으로 정산하고, 미전송이 확실할 때만 `NOT_SENT`로 예약을 해제합니다. 실패·취소·타임아웃이라도 원격 처리가 불명확하면 `UNKNOWN`으로 예약액 전액을 지출로 기록하고 동시 작업 슬롯을 유지합니다. 신뢰된 운영자가 원격 작업 종료를 확인한 후 `confirm_unknown_finished`로 슬롯만 해제하며 환불하지 않습니다. 재시작 후 미정산 예약은 DB에 남으며 자동 환불·자동 재호출하지 않습니다. `usage`, `reservation`, `reservation_for_run`은 소유자 ID로 범위를 제한한 내부 조회 메서드입니다. 후자는 재시작 후 실행 ID로 예약 상태를 찾습니다. 외부에 노출할 때는 호출자의 인증과 소유자 ID 검증을 별도로 적용해야 합니다.

`run_budgeted_analysis`는 내부 실험 경로에서 예약된 작업·검사·버전·digest와 Provider 모델을 대조하고, 최초 호출 전 전송 가능성을 기록합니다. 각 호출의 입력 토큰 계산 결과와 최대 출력이 남은 누적 한도 이내인지 생성 요청 전에 확인하며, 응답의 확인된 입력·출력 사용량을 다음 호출 전에 DB에 기록합니다. 정상 완료에는 누적 사용량으로 정산하고 전송 가능성 이후 오류에는 예약액 전액을 보수적으로 정산합니다. 검증된 참조는 취약점 확정을 의미하지 않습니다.

이 내부 함수는 사용자 인증, 작업 생성과 결과 저장을 제공하지 않으며 독립 프로세스, lease, 취소 및 재시작 조정 기능도 아닙니다. 프로세스가 중간에 종료되면 `MAYBE_SENT` 예약은 자동 재호출하지 말고 사용량 불명확으로 처리해야 합니다. 기본 실제 분석 POST는 계속 503입니다. 이 토큰·가격 검사는 실제 OpenAI 청구액의 절대 상한을 보장하지 않습니다.

예산 보호 내부 경로는 Provider의 자동 재시도가 꺼져 있을 때만 호출을 허용합니다. 로컬 프로세스가 종료되더라도 원격 요청의 실행이나 과금이 취소됐다는 의미는 아닙니다. 따라서 전송 가능성 기록 후 종료·타임아웃이 발생하면 `UNKNOWN`으로 보수적으로 정산해야 합니다. 테스트 전용 감독자도 단일 프로세스의 종료만으로 자손 전체의 종료를 증명할 수 없으므로 작업을 격리합니다. 운영 감독자는 아직 없습니다.

## 독립 Worker 준비 상태

마이그레이션 0017과 `AILeaseStore`는 예약된 작업의 DB 기반 원자적 선점, DB 시간 기준 heartbeat, 취소 요청 기록 및 fencing 토큰 검사를 제공합니다. 만료된 lease는 기존 프로세스 종료를 의미하지 않으므로 자동 재선점하거나 예약을 환불하지 않고 작업을 `UNKNOWN`으로만 표시합니다. 테스트에서 SQLite와 PostgreSQL의 두 실제 자식 프로세스가 같은 작업을 선점할 때 하나만 성공하는 것을 확인했습니다.

테스트 환경 전용 일회성 Worker는 기존 예산 보호 하네스를 호출하고 결과·정산·완료 상태를 fencing 검증과 같은 트랜잭션에 저장합니다. `supervise_test_job`은 ProcessRunner로 이 자식 프로세스를 시작하고, 취소 감지 또는 제한 시간 초과 후 기존 프로세스 그룹에 종료 신호를 보냅니다. 별도 세션으로 이탈한 자손의 종료는 확인하지 못하므로 격리합니다. 로컬 프로세스 종료는 원격 과금 취소를 보장하지 않습니다. 이 감독자는 테스트 전용이며 운영 프로세스 PID의 지속적인 추적, 서버 재시작 자동 스캔 및 안전한 재실행은 구현되지 않았습니다. 기본 실제 OpenAI POST를 활성화하지 마세요.


### 테스트 전용 Worker 명령

마이그레이션 0018까지 적용된 테스트 DB에 `test-fake` 작업과 유효한 예산 예약·대기 job이 이미 있을 때 backend 디렉터리에서 명시적으로 실행합니다. 실제 모델 요청은 수행하지 않습니다.

```sh
APP_ENVIRONMENT=test DATABASE_URL='<테스트 DB URL>' SNAPSHOT_ROOT='<테스트 스냅샷 디렉터리>' python -m app.services.ai_worker --test-fake --job-id '<job UUID>'
```

이 직접 명령은 별도 감독자의 강제 시간 제한과 종료 후 정산을 제공하지 않습니다. 테스트에서는 `supervise_test_job`이 `ProcessRunner`를 통해 이를 수행합니다.

### 지속 실행 Supervisor 실험 (테스트 전용)

격리된 테스트 DB와 스냅샷 디렉터리를 준비하고 `backend/`에서 다음 명령을 실행합니다. 다른 터미널에서 종료할 때는 SIGTERM 또는 Ctrl-C를 사용합니다.

```sh
APP_ENVIRONMENT=test DATABASE_URL='<격리된 테스트 DB URL>' SNAPSHOT_ROOT='<테스트 스냅샷 디렉터리>' \
  python -m app.services.ai_persistent_supervisor --test-fake --max-workers 1
```

이 명령은 `test-fake` 작업만 선점합니다. DB lease로 중복 실행을 막고 만료된 실행은 자동 재호출 없이 UNKNOWN으로 격리합니다. Supervisor가 비정상 종료된 뒤 기존 Worker가 살아 있다면 새 Supervisor는 해당 RUNNING 작업을 다시 시작하지 않습니다. 만료만으로 프로세스가 종료됐다고 판단하거나 예약 슬롯을 해제하지 않습니다.

아래 Linux 테스트 경로를 제외하면 재시작 후 고아 프로세스의 신원 확인과 감독은 지원되지 않습니다. 이 명령은 운영용이 아니며, 모든 환경에서 고아 Worker의 취소 및 종료 확인을 보장하지 않습니다. 프로세스 종료가 원격 요청이나 과금의 취소를 뜻하지도 않습니다. 실제 OpenAI 작업과 POST는 계속 비활성화된 상태로 유지해야 합니다.

### Linux 테스트 프로세스 식별과 재시작

마이그레이션 `0018`은 테스트 Worker의 Supervisor ID, 호스트·부팅·PID 네임스페이스 식별값, PID, 커널 시작 틱과 heartbeat를 저장합니다. 지원되는 Linux 환경의 Worker는 활성 lease와 fencing token으로 이를 등록한 후에만 분석을 시작합니다. Linux에서 pidfd, `/proc`과 비어 있지 않은 `/etc/machine-id`를 사용할 수 있으면 테스트 Supervisor가 다른 Supervisor가 시작한 `test-fake` Worker를 pidfd로 확인해 추적하고 해당 Worker에 취소 신호를 보낼 수 있습니다. pidfd는 재사용된 PID에 신호를 보내지 않도록 프로세스를 고정합니다.

이 기능은 단일 프로세스 Fake Worker에 한정되며 실제 Provider나 운영 Supervisor는 지원하지 않습니다. 식별 정보가 다르거나 읽을 수 없는 경우 신호를 보내지 않고 슬롯을 해제하지 않습니다. 기존 lease가 만료되면 UNKNOWN으로 격리하며, 원격 처리 가능성을 환불이나 재호출 근거로 삼지 않습니다. macOS와 pidfd를 사용할 수 없는 Linux 환경은 이 복구 기능이 비활성화됩니다. 고아 Worker의 자손 프로세스 그룹을 식별·종료하는 보장은 없으며 실제 운영을 위한 종료 감독과 다중 호스트 복구는 미완료입니다.


### 프로세스 트리 미확인 시 격리

프로세스 리더가 종료되거나 원래 프로세스 그룹에 종료 신호를 보내도 별도 세션으로 이탈한 자손이 남을 수 있습니다. 따라서 테스트 Supervisor는 트리 전체의 종료가 확인되지 않으면 즉시 작업과 보고서를 `UNKNOWN`으로 전환하고 실행 슬롯을 유지합니다. 전송 전 예약은 `RESERVED`로 유지하며, 전송 가능 상태는 기존 정책에 따라 최대 예약액으로 보수적으로 정산합니다. 어느 경우에도 자동 재실행하지 않습니다. 운영 Supervisor에는 위임된 cgroup 등 프로세스 트리를 안정적으로 격리하고 전체 종료를 검증할 수 있는 수단이 필요합니다. pidfd 하나나 PGID 일치만으로 이를 보장할 수 없습니다.

### OpenAI Provider의 네트워크 없는 Worker 검증

테스트 환경의 지속 Supervisor에 `--test-fake --test-openai-http`를 지정하면 독립 Worker가 실제 `OpenAIProvider`의 입력 토큰 사전 검사, 구조화 응답 처리, 예산 보호 하네스를 실행합니다. HTTP 전송은 메모리의 `httpx.MockTransport`로 고정되며, 키는 테스트 프로세스에서 임의 생성됩니다. 결과에는 `FAKE_HTTP_TEST_ONLY`가 기록됩니다. 이 경로는 실제 모델 호출이나 정확도 평가가 아닙니다.

코드 조사에서 AI 하네스, 그래프 탐색, 근거 검증, 스냅샷 읽기 및 OpenAI Python HTTP 경로에는 Terraform·Checkov CLI나 자식 프로세스 호출이 필요하지 않았습니다. Supervisor의 `ProcessRunner`는 독립 Worker를 생성하기 위해 사용됩니다. 코드 조사만으로 라이브러리나 네이티브 코드의 자식 생성을 배제할 수는 없습니다.

Fake HTTP Worker는 Python 감사 훅으로 `subprocess.Popen`, `os.fork`, `os.system`, `os.exec`, `os.posix_spawn` 등의 Python 이벤트를 거부합니다. 이 훅은 OS 샌드박스가 아니고 네이티브 코드의 직접 시스템 호출이나 훅 설치 전 작업을 막지 못합니다. 따라서 운영 단일 프로세스 계약은 강제되지 않았고, 프로세스 트리 미확인 시 `UNKNOWN` 격리와 슬롯 보존을 유지합니다. 실제 Provider Worker, 운영 Supervisor 및 OpenAI POST는 계속 비활성 상태입니다.

### OCI 격리 실험 (운영 미지원)

별도 테스트 명령으로 `module-guard-api:latest` 이미지의 네트워크 없는 컨테이너에서 Fake HTTP Worker를 실행할 수 있습니다. 이 실험은 Docker CLI와 해당 데몬에 대한 접근이 필요합니다. Docker 소켓 권한은 호스트 제어에 악용될 수 있으므로 API 컨테이너에 소켓을 마운트하거나 이 실험을 운영 Worker로 사용하지 마세요.

```sh
cd backend
AI_OCI_INTEGRATION=1 PATH=/usr/bin:/bin python -m pytest -q tests/test_ai_oci_isolation.py
```

SQLite와 내부 Docker 네트워크를 사용하는 테스트 PostgreSQL에서 Fake HTTP 보고서 저장과 예산 정산을 확인합니다. 별도 세션으로 이동한 자식과 손자가 있는 컨테이너를 런타임이 중지한 뒤 삭제되는지도 검사합니다. 테스트는 Docker 데몬, `module-guard-api:latest`와 `postgres:16-alpine` 로컬 이미지, Docker가 공유할 수 있는 pytest 임시 디렉터리가 필요합니다. 테스트 전용 코드만 실행하며 OpenAI와 Terraform은 호출하지 않습니다.

마이그레이션 `0019`는 테스트 작업에 컨테이너 전체 ID, 테스트 소유자 ID, 로컬 이미지 콘텐츠 ID 및 등록·승인·보고서 저장 단계를 기록합니다. 이 코드는 테스트 전용입니다. Supervisor가 죽으면 실행 단위의 안전한 재연결·취소, 생성과 등록 사이의 핸드셰이크, 원격 호출 전후의 예산 조정, 운영용 최소 권한 런타임 브로커는 제공하지 않습니다. `latest` 태그 역시 운영용 불변 이미지 식별자가 아닙니다. 따라서 OCI 실험은 운영 격리 완료를 뜻하지 않으며 기존 실제 OpenAI POST를 활성화할 수 없습니다.


### 테스트 OCI 승인과 슬롯 보류

테스트 감독자는 컨테이너 생성 후 런타임 ID·작업 라벨을 확인하고 DB에 등록한 뒤 승인합니다. OCI 테스트 Worker는 승인된 작업만 선점합니다. 보고서 및 확인된 금액은 fencing 트랜잭션에서 저장하지만 분석 상태는 `RUNNING`이고 OCI 단계는 `RESULT_SAVED`로 남으며 사용자 실행 슬롯은 유지됩니다. 테스트 전용 OCI Supervisor 또는 명시적 Finalizer 호출이 종료·삭제 증거를 기록하고 슬롯을 해제합니다. 만료 또는 불확실한 상태를 격리할 때 이미 확인해 정산한 금액을 환불하지 않습니다.

등록·승인은 테스트 코드가 수동으로 수행하며 운영 수준의 핸드셰이크가 아닙니다. 브로커로 시작한 Worker는 아래 "OCI 런타임 브로커"의 신원 검증을 거칩니다(직접 Docker 테스트 계층은 그렇지 않습니다). 등록 전 고아 탐색은 아래 "등록 전 고아 컨테이너" 절차를 따릅니다. 기록된 이미지 값은 Docker 로컬 이미지 콘텐츠 ID이며 레지스트리의 불변 manifest digest 검증이 아닙니다. 운영 브로커나 실제 OpenAI POST를 활성화하지 마세요.


### 테스트 OCI 종료와 슬롯 정리

`OCIProbeFinalizer`는 테스트 작업의 사용자, 전체 컨테이너 ID, 작업·테스트 소유자 라벨, 로컬 이미지 ID 및 Worker fencing token을 확인합니다. 실행 중이면 Docker `stop --time 2`로 정상 종료를 요청하고 런타임의 유예 시간 이후 강제 종료에 맡깁니다. 종료 상태와 종료 코드를 확인해 기록한 뒤 소유권을 재확인하고 삭제합니다. 데몬에 삭제 여부를 재조회해 기록한 후에만 DB 트랜잭션에서 `active` 감소와 작업·분석 완료를 함께 수행합니다. 금액은 다시 정산하지 않습니다. 마이그레이션 `0020`은 런타임 식별값, 종료 코드·시각, 삭제 시각, 정리 lease 및 슬롯 해제 여부를 기록합니다. 동일 완료 작업의 반복 호출은 슬롯을 다시 내리지 않습니다.

런타임 식별값은 Supervisor 호스트 이름과 Docker 데몬 ID의 해시이며 이미지 값은 레지스트리 manifest digest가 아닌 로컬 이미지 ID입니다. 종료·삭제 확인에 실패하거나 기존 종료·삭제 증거 없이 컨테이너가 사라지면 작업을 `UNKNOWN`으로 격리하고 슬롯을 유지합니다. Docker 삭제 직후 삭제 증거를 DB에 남기기 전에 프로세스가 죽은 경우에도 삭제를 추정하지 않습니다. 반면 삭제 증거가 기록된 뒤 중단됐다면 정리 lease가 만료되면 새 정리 token으로 재시도할 수 있습니다. `RESULT_SAVED`와 금액 정산을 확인한 정리 선점은 Worker lease를 무효화하며, Worker lease가 이미 만료됐더라도 Worker fencing 정보가 일치하면 정리할 수 있습니다.

이 Finalizer와 이를 호출하는 OCI Supervisor는 테스트 전용 코드입니다. 취소된 작업이나 미확인 원격 사용량을 자동 완료하지 않으며, 최소 권한 운영 브로커는 아직 없습니다. Docker 소켓을 API 서버에 노출하지 마세요. OCI 프로세스 종료는 원격 모델 요청의 취소나 과금 취소를 보장하지 않습니다.


### 테스트 OCI Supervisor 복구

격리 테스트 DB와 Docker 접근 권한을 가진 별도 테스트 프로세스에서 다음 명령으로 등록된 OCI 작업을 주기적으로 확인합니다. 기존 컨테이너를 새로 만들거나 모델을 재호출하지 않습니다.

```sh
cd backend
APP_ENVIRONMENT=test DATABASE_URL='<격리된 테스트 DB URL>' SNAPSHOT_ROOT='<테스트 스냅샷 경로>' \
  python -m app.services.ai_oci_test_supervisor --test-oci --docker /usr/local/bin/docker
```

등록 시 Docker 데몬과 테스트 호스트의 식별 해시를 기록한 작업만 자동 복구 대상으로 인정합니다. `RESULT_SAVED`와 `SETTLED`를 원자적으로 확인하면서 기존 Worker lease를 0으로 만들어 추가 모델 호출과 결과 기록을 차단한 다음 별도의 만료 가능한 cleanup token으로 정리를 선점합니다. 종료·삭제 확인 후에만 슬롯과 완료 상태를 원자적으로 전환합니다. cleanup token이 만료되면 새 정리자가 선점할 수 있고 이전 token은 정리 DB 변경에 사용할 수 없습니다. 기존 Worker lease 만료 자체가 종료나 환불을 뜻하지는 않습니다.

소유권·런타임·컨테이너가 확인되지 않으면 `UNKNOWN`으로 격리하고 슬롯을 유지합니다. 취소와 타임아웃은 아래 "취소·타임아웃 종료" 절차로 컨테이너 전체를 종료합니다. `REGISTERED`·`APPROVED` 컨테이너는 발견하되 자동 시작하지 않습니다. DB 등록 전 고아 컨테이너는 아래 절차로 자동 탐색합니다. 이 명령은 Docker 소켓에 강력한 권한이 필요한 테스트용 도구이며 운영 브로커가 아닙니다. 일반 API 서버에 Docker 소켓을 연결하거나 실제 OpenAI POST를 활성화하지 마세요.

테스트 환경 제한(원인 확정): 취소 요청 소실은 애플리케이션 SQL 결함이 아니라 호스트와 컨테이너가 SQLite 파일을 macOS Docker Desktop bind mount로 공유할 때의 일관성 문제입니다. `heartbeat`·결과 저장·완료 UPDATE는 모두 `cancel_requested IS false`를 조건으로 하고 어떤 코드도 `cancel_requested`를 `false`로 되돌리지 않으며(ORM은 변경된 컬럼만 갱신), 커밋된 취소가 보이는 연결에서는 항상 거부됩니다. `tests/oci_sqlite_probe.py`는 파일 sentinel로만 동기화하는 결정적 프로브로, 장기 연결을 가진 Worker 역할이 준비된 뒤 취소를 커밋하고 그 연결의 재조회와 heartbeat 결과를 기록합니다. 측정 결과: Linux 네이티브(컨테이너 tmpfs) 15/15, 호스트 로컬 파일시스템 15/15는 취소가 보이고 heartbeat가 거부됐지만, macOS bind mount는 7/15만 일관적이었고 4회는 취소 커밋 이후 오래된 연결의 heartbeat가 수락됐습니다. 따라서 Docker Desktop에서 SQLite OCI 변형은 시작 전에 "지원되지 않는 환경"으로 건너뜁니다(`tests/test_ai_oci_sqlite_sharing.py`). 건너뛴 테스트는 통과로 보지 않으며, 다중 프로세스 OCI 정합성은 격리 PostgreSQL 변형과 Linux 네이티브 파일시스템 프로브로 검증합니다.


### 취소·타임아웃 종료 (`OCIProbeTerminator`)

마이그레이션 `0021`의 `oci_deadline`은 시작 승인 시 DB 시계로 기록되는 실행 제한 시각이며(`approve_test_oci(timeout_seconds=900)`), Supervisor가 폴링마다 DB 시계와 비교하므로 재시작 직후에도 이미 지난 제한을 발견합니다. `RESULT_SAVED` 작업의 정상 Finalizer가 먼저 처리되며 `RESULT_SAVED` 이전에 기한이 지난 작업만 타임아웃으로 처리합니다.

종료 요청(취소 또는 타임아웃)은 하나의 조건부 UPDATE로 cleanup token을 선점하면서 `lease_until=0`과 `cancel_requested=true`를 기록해 이전 Worker의 하트비트·결과 저장을 차단합니다. 이후 런타임 식별값, 전체 컨테이너 ID, 작업·소유자 라벨, 로컬 이미지 ID를 확인한 컨테이너에만 `docker stop --time 2`(유예 후 강제 종료)를 보내고, 필요하면 `kill`을 보낸 뒤 `Running=false`를 다시 조회합니다. 종료 증거 저장 후 삭제하고 삭제를 재조회해 기록한 뒤에만 한 트랜잭션에서 작업을 `CANCELLED`(실행 `CANCELLED` 또는 `TIMED_OUT`)로 만들고 슬롯을 한 번 반환합니다. 별도 세션으로 이탈한 자손도 컨테이너와 함께 종료됩니다.

예산은 기존 정책을 따릅니다. 전송 전(`NOT_SENT`)이면 전액 해제(`RELEASED`)하고, 전송됐을 수 있으면(`MAYBE_SENT`) 예약액 전체를 지출로 확정하고 슬롯만 반환합니다(`UNKNOWN_CLOSED`, 환불 없음). 취소와 결과 저장은 먼저 확정된 쪽이 이깁니다. 취소가 먼저 커밋되면 Worker의 heartbeat·결과 저장은 `cancel_requested`/`lease_until=0` 조건으로 거부됩니다. 결과 저장(`RESULT_SAVED`)이 먼저 확정되면 종료기는 해당 작업을 선점하지 않고(`BUSY`) 이후 도착한 취소 요청이나 기한은 완료를 되돌리지 않으며, Finalizer가 종료·삭제를 확인한 뒤 정상 `COMPLETED`로 마무리합니다. 종료·삭제를 확인할 수 없거나 라벨·이미지가 일치하지 않으면 해당 컨테이너에 신호를 보내지 않거나 중단하고 `UNKNOWN`으로 격리하며 슬롯을 유지하고 자동 재시도하지 않습니다. 취소·타임아웃 작업은 `COMPLETED`가 되지 않습니다. 컨테이너 종료는 원격 모델 요청이나 과금의 취소를 보장하지 않습니다.


### 등록 전 고아 컨테이너 (`OCIOrphanRecovery`)

컨테이너 생성과 DB 등록 사이에 실행자가 죽으면 그 컨테이너는 DB에 흔적이 없습니다. 이를 막기 위해 실행자는 `docker create` **이전에** `begin_test_oci_intent`로 의도를 기록합니다(마이그레이션 `0022`의 `oci_nonce`, `oci_phase=INTENT`, 예상 로컬 이미지 ID, 런타임 식별값, 만료 시각을 `oci_deadline`에 재사용). 컨테이너에는 `moduleguard.test-owner`, `test-job`, `test-nonce` 라벨을 붙이고, 등록은 `register_test_oci(..., nonce=)`로 같은 의도를 소비합니다. nonce 없는 등록은 의도가 있는 작업에 거부됩니다.

- **Worker 차단:** 의도 상태의 작업은 어떤 Worker도 선점할 수 없습니다(OCI는 `APPROVED` 필요, 일반 Worker는 `oci_phase IS NULL` 필요). 등록되지 않은 컨테이너의 Worker는 Provider 호출 전에 종료되며 예약은 `NOT_SENT`로 남습니다.
- **발견:** Supervisor는 시작 시와 매 폴링마다 DB의 만료된 `INTENT` 작업만 조회하고, 해당 작업의 소유자·작업·nonce 라벨 세 개를 모두 요구하는 필터로 컨테이너를 찾습니다. 다른 컨테이너는 목록에도 오르지 않습니다. 만료 전 의도는 실행자의 등록 시간으로 보고 건드리지 않습니다.
- **채택:** 후보가 정확히 하나이고 nonce·로컬 이미지 ID·런타임 식별값이 기록된 의도와 같고 예약이 `NOT_SENT`일 때만, 한 번의 조건부 UPDATE로 컨테이너 ID를 등록하며 `cancel_requested`를 켭니다. 이로써 돌아온 이전 실행자의 등록·승인·Worker 선점이 모두 거부되고, 두 Supervisor 중 하나만 채택합니다. 이후는 기존 `OCIProbeTerminator`(사유 `ORPHANED`)의 검증된 종료·삭제·증거 저장·단일 트랜잭션 정리를 그대로 사용하며, 결과는 작업 `CANCELLED`/단계 `ORPHANED`, 실행 `CANCELLED`(`OCI_ORPHAN`)이고 미전송이므로 예약은 전액 해제됩니다.
- **불확실한 경우:** 후보가 없음(생성 전 중단), 둘 이상, 라벨·nonce·이미지·런타임 불일치, 예약이 `NOT_SENT`가 아님은 `UNKNOWN`(`ORPHAN_UNCONFIRMED`)으로 격리합니다. 어떤 컨테이너에도 신호를 보내지 않고 슬롯을 유지하며 환불·자동 재실행을 하지 않습니다. 생성 전 중단도 같은 이유로 수동 조사 대상입니다.
- **한계:** 의도 기록 없이 만든 컨테이너, 의도가 만료 전에 정리된 뒤 뒤늦게 생성된 컨테이너는 찾지 못합니다(어느 의도도 지목하지 않는 컨테이너는 보지 않습니다). 이 계층은 Docker 소켓이 필요한 테스트 전용이며 운영 브로커가 아닙니다.


### OCI 런타임 브로커 (`ai_oci_broker`, `ai_oci_broker_client`, `ai_oci_test_launcher`)

Docker에 닿는 코드를 한 프로세스로 분리합니다. Supervisor는 Docker 경로·소켓·`DOCKER_HOST` 없이 브로커 소켓만 사용하며(`--broker-socket`, `--docker` 금지), Finalizer·Terminator·고아 복구는 같은 이름 기반 런타임 인터페이스(`stop`/`kill`/`remove`/`inspect`/`exists`/`find_launch_candidates`) 위에서 그대로 동작합니다. 임의 Docker 인자를 넘기는 `_run`은 브로커 경로에 없습니다.

```sh
# 브로커 (Docker 접근 주체, 소유자 전용 0600 설정 파일에 키가 있음)
python -m app.services.ai_oci_broker --config /etc/module-guard/oci-broker.json
# Supervisor (Docker 접근 없음)
APP_ENVIRONMENT=test DATABASE_URL=... python -m app.services.ai_oci_test_supervisor --test-oci \
  --broker-socket /run/mg/broker.sock --supervisor-id <uuid> --broker-key-file <0600 file> --launch
```

**인증·인가.** 소켓은 0600이며 모든 요청은 Supervisor별 키로 HMAC 서명됩니다(시간 창 30초, 요청 nonce 재전송 거부). 인가는 매 호출 DB에서 다시 도출합니다. 작업 행의 `oci_test_owner`가 인증된 Supervisor여야 하고, 필요한 단계(`INTENT`/`REGISTERED`/`APPROVED`)여야 하며, 컨테이너는 브로커 라벨·소유자·작업 라벨을 모두 가져야 하고, 컨테이너 ID는 행에 등록된 값이어야 합니다(등록 전에는 해당 의도의 후보만). 요청은 ID만 전달하며 스키마에 없는 필드(`image`, `privileged`, `mounts`, `env`, `network`, `docker_args` 등)는 400입니다. 재전송 캐시는 메모리에만 있어 브로커 재시작 시 비지만 모든 상태 변경에 DB 선조건이 있어 재전송은 무해합니다.

**고정 컨테이너 정책.** 브로커가 이미지 콘텐츠 ID(`sha256:` 로컬 ID)로 직접 생성하고 생성 직후 `docker inspect`로 되읽어 하나라도 다르면 삭제하고 거부합니다: 비특권, 읽기 전용 루트, `cap-drop ALL`, `no-new-privileges`, 비루트 사용자(0 금지), PID/메모리/CPU 제한, 내부(`Internal`) 네트워크(시작 시 확인), 호스트 PID/IPC/UTS 미공유, 디바이스·포트·`Binds` 없음, 고정 환경변수와 고정 진입점, 코드는 이미지에 포함되고 호스트 코드 마운트는 없으며(`allow_code_mount` 테스트 전용 예외 제외), 작업의 스냅샷 파일 1개(`<sha256>.tar.gz`, DB에서 도출)만 읽기 전용으로 마운트됩니다. 경로는 요청이 아니라 브로커 설정과 DB에서만 옵니다(Docker 소켓·`/`·`/etc` 등 금지). 데몬 기본 seccomp가 unconfined일 수 있으므로(Docker Desktop이 그렇습니다) 명시적 seccomp 프로파일을 요구하고 되읽어 확인합니다. 설정에는 레지스트리 manifest digest(`image_digest`)를 선택적으로 고정할 수 있으며 지정하면 로컬 `RepoDigests`에 있어야 시작합니다. 서명 검증은 확장 지점일 뿐 구현되지 않았습니다.

**Worker 시작 신원.** Launch Intent(nonce·이미지·런타임·만료) 기록 후 브로커가 일회용 시작 비밀을 생성해 해당 컨테이너 환경에만 주입하고 Supervisor에는 해시만 줍니다. 등록(`register_test_oci(nonce=, start_hash=)`) 뒤 승인은 Supervisor가 아니라 브로커가 실제 컨테이너를 다시 조회해(라벨·이미지·정책·미시작 상태·환경의 비밀 해시) DB와 일치할 때만 `APPROVED`로 기록합니다(`approve_attested`). Worker는 `claim_attested`의 단일 `UPDATE`에서 비밀·nonce·**런타임이 부여한 호스트명(컨테이너 ID 앞 12자리)**이 등록된 전체 ID와 일치해야만 선점하고, 같은 문장에서 비밀 해시가 지워져 재사용되지 않습니다. 환경변수로 받은 컨테이너 ID는 신뢰하지 않습니다. 의도가 있는 작업은 기존 `claim`/`approve_test_oci` 경로가 모두 거부합니다. 신원 확인이 실패하면 Provider 호출 전에 종료되며 예약은 `NOT_SENT`로 남습니다.

**실패 의미.** 브로커에 연결할 수 없으면(`RuntimeUnavailable`) 상태·슬롯·환불을 그대로 두고 다음 폴링에서 재시도합니다. 브로커가 거부하거나 형식이 틀린/다른 컨테이너에 대한 응답을 하면 기존 정책대로 `UNKNOWN`으로 격리하고 슬롯을 유지하며 이미 전송 가능 상태인 요청은 재시도하지 않습니다.

**검증 범위와 한계(운영 준비 완료가 아님).**
- 검증됨(테스트 환경: macOS Docker Desktop, 격리 PostgreSQL 16, 내부 Docker 네트워크): 위 인증·스키마·정책 되읽기, 다른 Supervisor/비관리 컨테이너 거부, 승인·시작 선조건, Worker 신원 위조 거부, 브로커 크래시·재시작 후 재개, Supervisor가 Docker 없이 전체 흐름을 완료(실제 Worker 컨테이너, Fake HTTP).
- 미검증: 브로커와 Supervisor를 **다른 OS 사용자**로 분리한 배포(이 저장소는 구성하지 않으며 테스트에서는 같은 사용자라 소켓 파일 권한이 경계를 만들지 않음), 전용/rootless Docker 데몬, seccomp·AppArmor 프로파일, 이미지 서명, 레지스트리 manifest digest(로컬 빌드 이미지는 검증 불가), 컨테이너 이미지에 코드를 포함하는 배포(테스트 계층은 코드·스냅샷 디렉터리를 읽기 전용 호스트 마운트로 사용). 브로커 자체는 Docker 소켓을 가지므로 호스트 root에 준하는 권한을 가진다고 보아야 합니다.
- 실제 OpenAI POST는 계속 503이며 이 변경으로 활성화할 수 없습니다.


### Linux 운영 경계와 이미지·네트워크 정책 (`docs/ai-oci-deploy/`)

배포 파일(Worker `Dockerfile.worker`, systemd 유닛, `provision-users.sh`, seccomp 프로파일, `broker.json.example`)과
절차는 `backend/docs/ai-oci-deploy/README.md`에 있습니다. 새 코드: `ai_oci_egress.py`(Worker 측 전송, 두 OpenAI 호출만 gateway로),
`ai_oci_egress_gateway.py`(고정 업스트림·경로 허용 목록·공인 주소만·리다이렉트 거부·API 키 보유),
`ai_oci_probe.py`(브로커가 만든 컨테이너 안에서 커널이 실제 집행하는 것을 보고하는 테스트 전용 진입점),
브로커의 다중 HMAC 키(`SIGHUP` 재적재로 무중단 교체)와 소켓 그룹/모드, 마이그레이션 `0024`(`oci_image_digest`: 레지스트리 manifest digest를
로컬 콘텐츠 ID `oci_image_id`와 분리해 기록).

**이번 환경(macOS Docker Desktop, 비특권)에서 검증한 것**
- 브로커가 만든 Worker 컨테이너 내부에서 관측: caps 0, `NoNewPrivs=1`, 우리 seccomp 필터 적재(거부 syscall이 `EPERM`), cgroup v2 `memory.max`/`pids.max` 적용, 메모리 초과 시 OOM 종료(137), fork bomb이 PID 한도에서 정지, 읽기 전용 루트, 호스트 마운트 없음, Worker 환경에 API 키 없음, 직접 외부·메타데이터 연결 불가.
- egress: Internal Worker 네트워크 + gateway만 두 네트워크에 연결 + Fake HTTPS 업스트림에서, 허용 호출 성공(키는 gateway가 주입), 그 외 경로·메서드·호스트·쿼리·http 거부, 업스트림 리다이렉트 502·지연 504·초과 502, 어디에도(워커·gateway·업스트림 로그, `inspect`, 브로커 로그) 키 미노출. 사설·메타데이터·IPv4-mapped 주소 거부와 인증서 검증은 프로세스 내 테스트.
- 비특권 Linux 컨테이너에서 `provision-users.sh`와 `bind_socket()`으로 만든 사용자·모드 행렬: Supervisor는 브로커만, API·Worker·제3자는 브로커·Docker·키 접근 불가, 다른 Supervisor 키·브로커 설정·egress 키 접근 불가.
- HMAC 키 무중단 교체와 폐기 키 즉시 거부, 재시작 후 재전송 무해, 브로커 로그에 키·비밀 없음, 설정·키 파일 권한(0600) 강제.
- 기존 PostgreSQL OCI 흐름(Supervisor→브로커→Worker→DB→Finalizer→COMPLETED, 취소·타임아웃·재시작·고아·위조 신원)이 베이크된 이미지와 작업별 스냅샷 정책으로 통과.

**검증하지 못한 것(운영 준비 완료로 보지 않음)**: 실제 별도 OS 사용자·systemd로 분리된 Linux 호스트(`tests/test_ai_oci_linux_host.py`가 준비돼 있으나 미실행), 전용 rootless Docker 데몬과 cgroup 위임(위 cgroup 집행 관측은 Docker Desktop의 root 데몬 기준), 레지스트리 manifest digest 고정 이미지(로컬 빌드 이미지는 digest가 없음), 이미지 서명(미구현·`require_image_signature`는 시작 거부), AppArmor, 호스트 방화벽 수준의 egress 차단, Worker가 읽을 스냅샷 파일 ACL, 실제 OpenAI 엔드포인트와 TLS 체인. 실제 OpenAI POST는 계속 503입니다.
# 인증된 OCI 테스트 작업 생성

격리된 PostgreSQL 테스트 인스턴스의 데이터베이스 이름은 `mg_ai_test_`로 시작해야 하고,
API 서버에서 loopback 주소로 접속해야 합니다. `APP_ENVIRONMENT=test`,
`AI_TEST_OCI_ENABLED=1`, `AI_TEST_OCI_PROVIDER=test-fake`, 그리고 실제
`DATABASE_URL`과 정확히 같은 `AI_TEST_OCI_DATABASE_URL`을 명시해야 합니다. 이 검사는
운영자의 DB 격리 책임을 대체하지 않습니다. 조건이 어긋나면 503으로 닫힙니다.
환경 설정과 무관하게 HTTP 요청에서 실행 모드를 선택할 수 없습니다.

인증과 Origin 검증 후 `POST /api/scans/{scan_id}/ai-analyses`에 `Idempotency-Key`
헤더(1~128 ASCII 문자)를 보냅니다. 테스트 모드에서는 예를 들어
`{"id":"<run UUID>","job_id":"<job UUID>","status":"RUNNING","mode":"FAKE_HTTP_TEST_ONLY"}`를
반환합니다. `id`는 기존 GET 상세 조회와 Location에 사용되는 실행 ID이며, `job_id`는
Supervisor가 처리하는 작업 ID입니다. 실행 행은 `RUNNING`, 작업은 `QUEUED` 및
OCI `PENDING`으로 저장됩니다. 동일 사용자와 키의 같은 입력은 같은 ID를 반환하고,
다른 입력은 409입니다. 예산 또는 동시 실행 한도 초과는 429입니다. 기존 완료 결과는
완전한 입력 동등성과 결과 유효성 확인이 구현될 때까지 재사용하지 않습니다.
계정 행 잠금으로 요청을 직렬화하며 실행, 예약, 작업은 한 트랜잭션에서 커밋됩니다.
이 단계에서는 Docker와 모델 호출을 실행하지 않습니다. 실제 OpenAI 실행은 계속 비활성입니다.

Broker 설정에 `egress_gateway_url`을 명시한 OCI 테스트 Worker는 기존 OpenAIProvider의
두 API 요청을 `GatewayTransport`로 전달합니다. 전송 계층은 고정된 내부 Gateway 주소로만
요청을 재작성하고 Worker의 Authorization 헤더를 제거합니다. Gateway가 별도의 키 파일에서
읽은 테스트 키를 붙여 TLS로 Fake upstream에 전달합니다. Gateway 설정이 없는 기존 테스트는
종전의 메모리 Fake HTTP 경로를 유지합니다. Gateway 설정은 OCI 테스트 이외의 Worker에서는
거부되며, 실제 OpenAI 키나 유료 호출을 활성화하지 않습니다.

격리 PostgreSQL과 실제 Docker가 준비된 환경에서 `AI_OCI_INTEGRATION=1`과 Terraform이
없는 제한된 PATH를 설정하고 `tests/integration/test_ai_oci_api_gateway.py`를 선택 실행하면
인증 POST부터 내부 네트워크의 Broker·Worker·Gateway·Fake HTTPS upstream, 결과 저장과
Finalizer까지 확인합니다. 이 테스트 결과는 Linux 운영 호스트 격리나 실제 OpenAI 연결을
검증한 것으로 취급하지 않습니다.

#### 격리 OCI 통합 테스트 재현

- 새 Python 3.12 가상환경에 `backend/requirements.txt`와 `backend/pyproject.toml`의
  `test` extra를 설치합니다. 테스트 TLS 인증서 생성에 필요한 `cryptography`는 기존
  `rfc3161-client` 의존성으로 설치됩니다. 일부 패키지만 설치한 환경은 사용할 수 없습니다.
- 격리된 테스트 전용 Docker 데몬에 `postgres:16-alpine`과 현재 소스의
  `module-guard-api:latest` 이미지가 필요합니다. 후자는 저장소 루트에서
  `docker build -t module-guard-api:latest backend`으로 준비할 수 있습니다. 기존 이미지의
  태그를 덮어쓰지 않도록 공유 데몬에서 이 명령을 실행하지 마세요. 테스트는 해당 이미지에서
  코드 해시로 구별되는 Worker 이미지를 빌드하며 `/usr/local/bin/docker`를 사용합니다.
- 테스트는 자체 일회용 PostgreSQL과 내부 네트워크, Fake HTTPS upstream을 생성합니다.
  실제 API 키나 사용자 DB는 제공하지 않습니다. Terraform이 없는 PATH에서 backend 디렉터리의
  가상환경 Python으로 다음 명령을 실행합니다.

  ```sh
  env PATH=/usr/bin:/bin AI_OCI_INTEGRATION=1 .venv/bin/python -m pytest -q \
    tests/integration/test_ai_oci_api_gateway.py
  ```

- 브라우저 변형을 포함하려면 Node·프론트 의존성·Playwright Chromium을 준비하고,
  `NEXT_PUBLIC_API_BASE_URL=http://localhost:18998`, `NEXT_OUTPUT=server`로 프론트를 빌드해
  `localhost:3198`에서 실행합니다. 위 pytest 명령에 `AI_BROWSER_OCI=1`과 Node 실행 파일의
  절대 경로를 담은 `AI_BROWSER_NODE`를 추가합니다. 두 포트는 테스트 전용으로 비워 두며,
  CORS 우회는 사용하지 않습니다.

  ```sh
  # 저장소 루트에서, 격리된 테스트 환경에만 설치·실행
  npm ci
  npx playwright install chromium
  NEXT_PUBLIC_API_BASE_URL=http://localhost:18998 NEXT_OUTPUT=server npm run build
  NEXT_OUTPUT=server npm run start -- -p 3198
  ```

현재 공통 CI의 PostgreSQL 작업은 통합 head에서 `alembic downgrade base`를 요구하므로,
AI 데이터 보호를 위한 downgrade 거부 정책과 충돌합니다. CI 담당자가 기존 main 계보의
downgrade 검사와 통합 head의 downgrade 거부·데이터 보존 검사를 분리해야 합니다. 또한
AI 작업 생성 테스트는 `127.0.0.1`의 `mg_ai_test_` 접두사 DB를 요구하고, 통합 마이그레이션
테스트에는 별도 `AI48_UNIFIED_TEST_ADMIN_URL`과 기존 AI 계보를 보존한
`AI48_LEGACY_BACKEND`가 필요합니다. 현재 CI의 `localhost/ci` 설정만으로는 이 테스트들이
실행되지 않거나 격리 조건을 통과하지 못합니다.
기존 Broker의 일회성 Worker 시작 비밀은 컨테이너 환경변수로 전달되므로 Docker daemon에
접근할 수 있는 주체는 시작 전 `inspect`로 볼 수 있습니다. Gateway 키는 이 비밀과 별개이며
Worker에 전달되지 않습니다. 시작 비밀의 환경변수 노출 제거는 아직 구현하지 않았습니다.
