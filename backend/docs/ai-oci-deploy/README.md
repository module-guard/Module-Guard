# AI OCI Worker — Linux 운영 배포 가이드

> **상태: 배포 구조와 테스트는 준비됐지만 실제 Linux 호스트에서는 검증되지 않았습니다.**
> 이 저장소의 테스트는 macOS Docker Desktop(LinuxKit VM, root 데몬)과 비특권 Linux 컨테이너에서만
> 실행됐습니다. 아래 "검증 상태" 표의 *호스트 검증 필요* 항목은 Linux 호스트에서
> `tests/test_ai_oci_linux_host.py`를 통과시키기 전까지 운영 준비 완료가 아닙니다.
> 실제 OpenAI POST는 계속 503이며 이 문서의 어떤 단계도 그것을 켜지 않습니다.
>
> 파일 위치: 이 디렉터리는 `backend/docs/` 아래에 둡니다(AGENTS.md의 #48 파일 소유권 때문에
> `Dockerfile`·`docker-compose*.yml`·`backend/Dockerfile`은 수정하지 않고 AI 문서 영역에 둠).

## 1. 아키텍처

```
API 서버(mg-api) ──✗ Docker 없음, ✗ 브로커 없음
Supervisor A/B  ──(AF_UNIX 0660, HMAC)──► Broker(mg-broker) ──► 전용 rootless dockerd
                                                                   │  (소켓 0600, /run/mg-docker)
        DB(PostgreSQL) ◄── 인가·선조건 ── Broker                    ▼
                                           Worker 컨테이너 (network: mg-worker, internal)
                                                   │ http          ▲
                                                   ▼               │ (유일한 외부 경로)
                                           Egress gateway ───TLS──► api.openai.com:443 (고정)
                                           (mg-worker + mg-egress 두 네트워크에 연결)
```

| 주체 | OS 사용자 | 접근 가능 | 접근 불가 |
|---|---|---|---|
| API 서버 | `mg-api` | 스냅샷 디렉터리(소유) | Docker, 브로커 소켓, 설정·키 |
| Supervisor | `mg-supervisor-a/b` | 브로커 소켓(그룹 `mg-broker-clients`), 자기 키 파일 | Docker 소켓, 브로커 설정, 다른 Supervisor 키, egress 키 |
| Broker | `mg-broker` | 전용 rootless dockerd 소켓, 브로커 설정(모든 HMAC 키), 스냅샷(읽기) | Supervisor 키 파일 |
| Worker | 컨테이너 uid 10001 | 자기 스냅샷 파일 1개(읽기 전용), egress gateway | 호스트 경로, Docker, 브로커, API 키 |
| Egress gateway | 컨테이너 | 고정 업스트림 1개, API 키 파일 | — |

## 2. 프로비저닝 (운영자가 한 번, root)

```sh
sudo sh docs/ai-oci-deploy/provision-users.sh        # 또는 sysusers.d / tmpfiles.d 파일 사용
sudo install -m 0600 -o mg-broker docs/ai-oci-deploy/seccomp-worker.json /etc/mg/broker/seccomp-worker.json
```
이 스크립트는 `mg-*` 계정과 디렉터리·모드만 만들며 기존 계정, Docker 설정, 호스트 파일은 건드리지 않습니다.
비특권 Linux 컨테이너에서 같은 스크립트와 `bind_socket()`으로 권한 행렬을 검증했습니다
(`tests/test_ai_oci_linux_userland.py`). 실제 호스트 검증은 `tests/test_ai_oci_linux_host.py`.

## 3. 전용 rootless Docker 데몬 (운영자가 수행, 이 저장소는 실행하지 않음)

사전 조건(호스트 변경이므로 운영자가 직접 확인·적용):
1. cgroup v2: `stat -fc %T /sys/fs/cgroup` → `cgroup2fs`.
2. 컨트롤러 위임: `/etc/systemd/system/user@.service.d/delegate.conf`에 `Delegate=cpu cpuset io memory pids`.
   위임이 없으면 `--memory/--pids-limit/--cpus`가 조용히 무시될 수 있습니다 → 호스트 테스트가 이를 잡습니다.
3. `newuidmap`/`newgidmap`, `/etc/subuid`·`/etc/subgid`에 `mg-broker` 범위, `slirp4netns` 또는 `pasta`, `fuse-overlayfs`(필요 시).
4. `mg-oci-docker-rootless.service` 설치 후 시작. 소켓은 `/run/mg-docker/docker.sock`(0600, 소유 `mg-broker`).

데몬이 rootless인지, 한계가 실제 적용되는지는 문서가 아니라 테스트로 확인합니다:
`docker info`가 `rootless`와 cgroup v2를 보고하고, `--memory 64m` 컨테이너가 OOM으로 종료(137)되며 `/sys/fs/cgroup/memory.max`가 64 MiB여야 합니다.

## 4. Worker 이미지 정책

- 코드는 이미지에 포함(`Dockerfile.worker`), **호스트 코드 bind mount 없음**. 브로커 설정에 `code_dir`을 두려면 `allow_code_mount: true`가 필요하며 운영에서는 금지.
- 승인 이미지는 레지스트리 **manifest digest**(`image_digest`)로 고정하고, 그 digest를 pull한 뒤 데몬이 보고하는 **로컬 콘텐츠 ID**를 `image_id`로 기록합니다. 두 값은 다르며 혼용하지 않습니다(DB `oci_image_id` = 로컬 ID, `oci_image_digest` = manifest digest).
- 브로커는 시작 시 `image_id`가 존재하고 `image_digest`가 로컬 `RepoDigests`에 있는지 확인하고, 컨테이너는 태그가 아닌 `sha256:` ID로 생성하며, 실행 후 `Image`가 다르면 거부합니다. `require_digest: true`면 digest 없이는 시작하지 않습니다.
- **이미지 서명 검증은 구현되지 않았습니다.** `require_image_signature: true`는 브로커가 시작을 거부(fail-closed)하도록만 합니다. 서명 검증 도입 전에는 실제 Provider를 활성화하지 마세요.
- 고정 정책(생성 직후 `docker inspect`로 되읽어 하나라도 다르면 삭제·거부): 비루트 uid(0 금지), 읽기 전용 루트, `cap-drop ALL`, `no-new-privileges`, **명시적 seccomp 프로파일**(데몬 기본값이 unconfined일 수 있음 — Docker Desktop이 그렇습니다), 선택적 AppArmor, PID·메모리·CPU 제한, Internal 네트워크, 호스트 PID/IPC/UTS 미공유, 디바이스·포트·`Binds` 없음, 환경변수·진입점 고정.
- 스냅샷: 작업의 `snapshot_sha256`을 DB에서 도출해 `<snapshot_root>/<sha>.tar.gz` **파일 1개**만 읽기 전용으로 마운트합니다. Worker uid(10001)가 읽을 수 있도록 ACL을 설정하세요
  (예: `setfacl -m u:10001:r /var/lib/mg/snapshots/<sha>.tar.gz`; rootless에서는 subuid 매핑된 uid 기준).
  임의 호스트 경로는 어떤 요청으로도 마운트되지 않습니다.

## 5. OpenAI 네트워크 경로

코드 확인: `OpenAIProvider`는 `POST https://api.openai.com/v1/responses/input_tokens`와 `POST .../v1/responses`만 호출합니다.

```sh
docker network create --internal mg-worker        # Worker 네트워크: 외부 경로 없음
docker network create mg-egress                   # gateway 전용 외부 경로
docker create --name mg-egress --network mg-worker --network-alias mg-egress \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --mount type=bind,src=/etc/mg/egress/openai.key,dst=/secrets/openai.key,readonly \
  --env GW_UPSTREAM_HOST=api.openai.com --env GW_API_KEY_FILE=/secrets/openai.key \
  --entrypoint python <worker-image> -m app.services.ai_oci_egress_gateway
docker network connect mg-egress mg-egress && docker start mg-egress
```
- Worker는 `GatewayTransport`(`ai_oci_egress.py`)로 위 두 호출만 gateway에 보냅니다. 다른 호스트·경로·메서드·쿼리·http는 **전송 전** 거부, 리다이렉트는 따르지 않음.
- Gateway는 고정 업스트림만, 경로·메서드 허용 목록, 모든 해석 주소가 공인 주소일 때만(사설·루프백·링크로컬·메타데이터·CGNAT·IPv4-mapped 거부), 해석된 주소로 연결해 인증서를 호스트명으로 검증, 업스트림 3xx는 502, 크기·시간 제한, **API 키는 gateway만 보유**(Worker 환경·이미지·`docker inspect`에 없음), 로그에는 메서드·경로·상태만 기록.
- 이 gateway는 일반 프록시가 아닙니다(CONNECT 없음). Worker 네트워크에 gateway 외의 컨테이너를 붙이지 마세요.
- 한계: gateway는 호출자를 인증하지 않습니다(네트워크 격리에 의존). DNS는 gateway 컨테이너의 리졸버를 신뢰합니다. 이 경로는 Fake HTTPS 업스트림으로만 검증했습니다.

## 6. 비밀과 키

| 비밀 | 위치 | 비고 |
|---|---|---|
| OpenAI API 키 | `/etc/mg/egress/openai.key`(0400, `mg-broker`) → gateway 컨테이너 | Worker·이미지·Git·`docker inspect`(Worker)에 없음 |
| Supervisor HMAC 키 | Broker 설정(0600) + 해당 Supervisor 키 파일(0400) | 브로커·해당 Supervisor만 |
| Worker 시작 비밀 | Worker 컨테이너 환경(일회용, DB에는 해시만) | `docker inspect` 권한자=브로커뿐; 클레임 시 소진 |

**HMAC 키 교체(재시작 없이)**: ① 설정에 새 키 추가(`keys`에 두 항목) → `systemctl reload mg-oci-broker`(SIGHUP) ② Supervisor를 새 키/ID로 전환 ③ 구 키 삭제 → reload. 삭제된 키는 즉시 거부되고, 잘못된 설정으로 reload하면 직전 키 표가 유지됩니다.
브로커 재시작 시 재전송 캐시는 비지만 모든 상태 변경에는 DB 선조건이 있어 재전송은 무해합니다(테스트됨).

## 7. 검증 상태

| 항목 | macOS Docker Desktop / 비특권 컨테이너 | 실제 Linux 호스트 |
|---|---|---|
| 정책 되읽기(권한·caps·seccomp·마운트·제한) | 검증됨 | 호스트 테스트 필요 |
| 컨테이너 내부 커널 집행(caps=0, NoNewPrivs, seccomp 2, cgroup v2 한계, OOM, PID) | 검증됨(루트 데몬, VM) | **rootless에서 필요** |
| 별도 OS 사용자 권한 행렬 | 비특권 컨테이너에서 provision 스크립트로 검증 | **호스트 테스트 필요** |
| API/Supervisor의 Docker 소켓 접근 차단 | 소켓 권한 행렬로 검증 | **호스트 테스트 필요** |
| 전용 rootless 데몬, cgroup 위임, 네트워크 | 미검증 | **필요** |
| 이미지 manifest digest ↔ 로컬 ID | 로컬 빌드라 digest 없음(코드 경로만) | **레지스트리 이미지로 필요** |
| 이미지 서명 | 미구현 | 미구현 |
| egress 격리(Fake HTTPS) | 검증됨(Docker Desktop VM 네트워크) | 호스트 방화벽 포함 필요 |
| AppArmor | 미검증 | 지원 호스트에서 필요 |
