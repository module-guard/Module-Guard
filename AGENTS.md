[공통 규칙 — 반드시 지킬 것]
이 저장소는 Module-Guard(Terraform 모듈 보안 분석 플랫폼)다.
백엔드는 backend/ (FastAPI, SQLAlchemy, PostgreSQL, Alembic), 프론트는 저장소 루트 (Next.js, TypeScript, openapi-fetch)다.
팀원 5명이 동시에 작업하므로 아래 규칙을 어기면 머지 충돌이 난다.

1. 파일 소유권: 내 역할 프롬프트의 [내 담당 파일]에 있는 파일만 수정하거나 새로 만든다.
   그 밖의 파일은 읽기만 한다. 다른 담당자 파일을 고쳐야 할 것 같으면 고치지 말고,
   작업 끝에 "다른 담당자에게 요청할 변경" 목록으로 보고한다.
2. 아무도 수정하지 않는 파일:
   backend/app/main.py, backend/app/models/**, backend/alembic/** (DB 마이그레이션 금지, head는 0009 유지),
   backend/app/schemas/analysis.py, backend/app/correlation/**, backend/tests/conftest.py,
   backend/README.md, docker-compose*.yml, Dockerfile, backend/Dockerfile,
   backend/requirements*.txt, backend/pyproject.toml.
3. 생성 파일: openapi.json, src/api/generated/** 는 프론트 담당만 커밋한다.
   백엔드 담당은 확인용으로 생성했더라도 커밋 전에 되돌린다.
4. API 변경은 추가만 한다. 기존 경로·필드·쿼리 이름을 지우거나 바꾸지 않는다.
   새 필드에는 기본값을 준다. 프롬프트의 [API 계약]은 이름·타입을 그대로 따른다
   (프론트가 이 계약으로 먼저 개발한다). 바꿔야 하면 구현 전에 팀에 알린다.
5. 테스트와 fixture는 내 담당으로 적힌 테스트 파일·디렉터리나 새 파일에만 추가한다.
6. 문서는 backend/docs/ 아래 내 담당 문서 파일만 수정한다.
7. 보안 규칙 유지: terraform init/plan/apply 실행 금지, subprocess는 app/utils/subprocess.py의
   ProcessRunner만 사용, shell=True 금지, 외부 도구의 오류 원문(stderr)을 응답·로그에 노출하지 않는다.
8. 끝내기 전 확인 (backend/에서): pytest -q -m 'not checkov and not postgres',
   ruff check ., ruff format --check . 가 모두 통과해야 한다.
   기존 테스트를 지우거나 기대값을 느슨하게 바꾸지 않는다. 기대값을 바꿔야 하면 이유를 보고에 적는다.
9. 커밋은 내 브랜치에만 하고 main에 직접 push하지 않는다. PR 전에 main으로 rebase한다.
10. 작업이 끝나면 보고한다: 바뀜 파일 목록, 추가한 API와 응답 예시 JSON, 테스트 결과,
    다른 담당자에게 요청할 변경.

[Issue #48 전체 프로젝트 통합 전용 예외]
이번 통합에 한하여 backend/app/main.py는 기존 라우터·Origin 정책을 유지하면서 AI 라우터와 Idempotency-Key 허용 헤더를 추가할 수 있고, backend/app/models/__init__.py에는 기존 모델과 함께 AI 모델 등록을 추가할 수 있다. AI 관련 코드·테스트·문서, 프론트엔드 및 공식 API 계약 생성물의 통합을 허용한다. 기존 main 마이그레이션과 ai48_unified_01을 보존하고 과거 AI revision을 재도입하지 않는다. 그 밖의 공통 소유권과 보안 규칙은 유지한다.

[Issue #48 마이그레이션 테스트 분리 예외]
SQLite의 기존 main revision 검증과 PostgreSQL의 통합 head 전체 ORM 검증을 분리하기 위해 backend/tests/integration/test_migrations.py, test_integrity_migration.py 및 직접 관련된 마이그레이션 테스트 fixture만 수정할 수 있다. 기존 마이그레이션·ORM·AI 실행 코드의 변경을 허용하지 않는다.

[Issue #48 OCI nonce ORM 정합성 예외]
이번 정합성 수정에 한해 backend/app/models/ai_worker_job.py의 oci_nonce 인덱스 선언과 그 직접 관련 테스트를 수정할 수 있다. 마이그레이션과 다른 ORM·실행 코드는 변경하지 않는다.

[Issue #48 계보 마이그레이션 테스트 예외]
이번 회귀 수정에 한해 backend/tests/integration/test_lineage.py의 0011 backfill 테스트가 기존 main 계보를 명시적으로 검증하도록 수정할 수 있다. 기존 assertion과 downgrade·재적용 검증 및 통합 마이그레이션 정책은 유지한다.

[Issue #48 최신 main 통합 예외]
이번 통합에 한해 최신 main의 디자인과 기존 기능을 유지하면서 AI 분석 패널과 검증된 그래프 경로를 연결하고, 기존 라우터·모델에 AI 등록을 추가할 수 있다. 기존 마이그레이션 의미와 DB 보호 정책 및 그 밖의 소유권 규칙은 유지한다.

[Issue #48 PR CI 회귀 예외]
PR #74의 격리 PostgreSQL·실제 OCI 브라우저 CI와 직접 관련된 워크플로, 테스트 설정 및 fixture만 수정할 수 있다. 통합 마이그레이션의 보호 정책과 운영 AI 차단은 변경하지 않는다.

[Terraform 반복자 데이터 흐름 분석 예외]
이번 작업에 한해 backend/app/graphs/flow_builder.py, backend/app/parsers/hcl.py 및 필요한 경우 references.py, src/components/security-badge.tsx와 직접 관련된 테스트만 수정할 수 있다. 다른 소유권 및 보안 규칙은 유지한다.

[안전 재검사 백엔드 예외]
이번 작업에 한해 검사 API·서비스·저장소, 스냅샷 무결성 및 직접 관련 테스트의 최소 변경을 허용한다. 기존 모델과 마이그레이션은 변경하지 않는다.

[안전 재검사 멱등성 예외]
이번 작업에 한해 재검사 API·서비스·저장소와 직접 관련 모델 및 테스트의 최소 변경을 허용한다. 기존 마이그레이션은 변경하지 않는다.

[안전 재검사 유실 복구 예외]
이번 작업에 한해 backend/app/services/dispatcher.py의 대기 집합·재검사 sweep 스레드와 직접 관련 테스트의 최소 변경을 허용한다. 모델·마이그레이션·설정은 변경하지 않는다.

[안전 재검사 CI 복구 예외]
이번 작업에 한해 재검사 API 계약 생성물(openapi.json, src/api/generated/schema.d.ts)의 재생성과 .github/workflows/ci.yml PostgreSQL 작업의 mg_rescan_test 생성·TEST_RESCAN_DATABASE_URL 설정만 허용한다. 다른 CI 작업과 배포 구성은 변경하지 않는다.
