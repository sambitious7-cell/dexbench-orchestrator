# DexBench Orchestrator

DexBench의 Retail, Logistics, Manufacturing, Hotel 네 도메인에서 로봇 네 대를 동시에 운영하는 상위 시스템입니다.

로봇의 실행 응답과 센서 관측을 분리해 작업 성공 여부를 판정하고, 통신 단절·센서 가림·확인된 실패가 발생하면 재시도·보류·재개·원격 조작자 이관 중 적절한 조치를 선택합니다.

이 프로젝트는 CPU 기반 가상 실행기를 사용합니다. Isaac Sim은 실행이 끝난 뒤 실행기 기록을 USD로 재생하고 영상을 만드는 표시 계층입니다.

## 과제 범위

각 도메인에 세 작업씩, 총 12개 작업을 정의했습니다. 각 도메인에는 DexBench World 작업 하나를 포함합니다.

| 도메인 | World 작업 | 추가 작업 |
|---|---|---|
| Retail | Drink from a fridge shelf | 진열 상품 정렬, 가격 라벨 부착 |
| Logistics | Box from cage to conveyor | 바코드 방향 전환, 박스 적층 |
| Manufacturing | Drawer into a washer | 나사 토크 체결, 배선 묶기 |
| Hotel | Plate stack to a cart | 수건 접기, 테이블 닦기 |

작업은 `Task → Skill → Action` 계층으로 표현합니다.

- **Action**: Picking, Stacking, Fastening처럼 조작 목적을 나타내는 DexBench 분류
- **Skill**: `pick.constrained`, `fasten.torque`처럼 실행 가능한 능력
- **Task**: 여러 Skill을 순서대로 조합한 산업 작업

DexBench의 16개 Action은 [catalog/dexbench.toml](catalog/dexbench.toml)에 등록되어 있습니다. 현재 작업 카탈로그는 과제 조건을 만족하는 12개 Action을 실행합니다. 새 작업이 기존 Skill을 사용한다면 작업 정의만 추가하면 됩니다.

## 시스템 구조

```text
작업 카탈로그 + 작업 지시
          ↓
      Orchestrator
          ↕ Command / Response / Observation
      가상 실행기
       ├─ Robot × 4
       ├─ Sensor models
       ├─ Network
       └─ Actual world state
          ↓
    events.jsonl / truth.jsonl
          ↓
      사후 검증기
```

### 상위 시스템

`fleet.orchestrator`는 다음 메시지만 사용해 판단합니다.

- `Response`: 로봇의 명령 처리 결과
- `Heartbeat`: 로봇 링크의 생존 신호
- `Observation`: 카메라·토크·고유수용 센서 관측
- `JournalEntry`: 재연결 후 명령 처리 상태
- `OperatorReport`: 원격 조작자 처리 결과

상위 시스템은 실행기의 실제 상태와 장애 설정을 읽지 않습니다. 실행 후 사후 검증기만 `events.jsonl`과 `truth.jsonl`을 함께 읽습니다. [tests/test_boundaries.py](tests/test_boundaries.py)가 패키지 import 경계를 검사합니다.

### 실행기

`fleet.sim`은 실행기 내부의 실제 상태를 관리합니다.

- 0.1초 단위 가상 시간
- Skill 실행 단계: 접근 30% → 작업 40% → 후퇴 30%
- 작업 단계 종료 시 Skill의 post 효과 적용
- 센서 주기·노이즈·가림
- 메시지 지연·유실·링크 단절
- 명령 Journal
- 결정적인 Fault와 원격 조작자 스크립트

현재 실행기는 실제 IK·VLA 정책·PhysX 조작을 수행하지 않습니다. 작업 상태 전이와 통신·관측·복구를 검증하기 위한 모델입니다.

## 작업 정의

작업 하나에 파일 하나를 사용합니다. 작업 파일에는 지시문, 인자, Skill 순서, 성공 조건을 적습니다.

```toml
id = "LG-3"
domain = "logistics"
name = "Stack a box on a pallet"
world = false

[params]
box = "box_33"
source = "infeed_1"
slot = "pallet_1.L1.S2"
tol_mm = 10
tol_deg = 3
settle_s = 2

[[steps]]
skill = "pick"
args = { object = "{box}", source = "{source}" }

[[steps]]
skill = "transport"
args = { object = "{box}", destination = "pallet_1.approach" }

[[steps]]
skill = "stack"
args = { object = "{box}", target = "{slot}", tol_mm = "{tol_mm}", tol_deg = "{tol_deg}", settle_s = "{settle_s}" }

[success]
all = [
  { pred = "pose_within", object = "{box}", target = "{slot}", tol_mm = "{tol_mm}", tol_deg = "{tol_deg}" },
  { pred = "stable", object = "{box}", seconds = "{settle_s}" },
  { pred = "hand_empty" },
]
```

### 상태 술어

술어는 현재 상태에 대한 작은 질문입니다.

| 술어 | 의미 |
|---|---|
| `at` | 물체가 특정 위치에 있는가 |
| `in_hand` | 물체가 로봇 손에 있는가 |
| `hand_empty` | 로봇 손이 비어 있는가 |
| `pose_within` | 목표 위치·자세 오차 안에 있는가 |
| `stable` | 일정 시간 움직이지 않고 안정됐는가 |
| `measure_in_range` | 토크·커버리지 등 측정값이 범위 안인가 |
| `state_is` | 물체가 `seated`, `barcode_up` 같은 상태인가 |

작업 성공 조건은 모든 술어가 참이어야 합니다. 측정 술어에는 증거 센서를 지정합니다.

```text
torque_nm(screw) in [1.08, 1.32] [tool_controller]
protrusion_mm(drawer) ≤ 1 [cam_fixed]
```

## 실행 명령

Python 3.11 이상이 필요합니다. 프로젝트 실행에는 외부 Python 패키지가 필요하지 않습니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m fleet validate
```

정상 시나리오 실행:

```powershell
.\.venv\Scripts\python.exe -m fleet run scenarios/s1_normal.toml
```

상세 이벤트 대신 요약만 출력하려면 `--quiet`를 사용합니다. 실행과 로그 생성은 동일합니다.

```powershell
.\.venv\Scripts\python.exe -m fleet run scenarios/s1_normal.toml --quiet
```

모든 시나리오 실행·사후 검증·재현성 확인:

```powershell
.\.venv\Scripts\python.exe -m fleet run-all
```

`run-all`은 15개 시나리오를 실행하고 다음을 확인합니다.

- 12개 작업 완료 여부
- `events.jsonl`, `truth.jsonl`, `audit.json` 생성
- 사후 검증과 시나리오 기대 결과
- 다른 `PYTHONHASHSEED`의 자식 프로세스 재실행
- `scenarios/expected.sha256`와 기준 해시

끝난 실행을 다시 사후 검증합니다.

```powershell
.\.venv\Scripts\python.exe -m fleet audit runs/x1_torque_at_boundary --all
```

두 실행의 로그가 처음 갈라지는 위치를 확인합니다.

```powershell
.\.venv\Scripts\python.exe -m fleet diff runs/s4c_fasten_done runs/s4d_fasten_not_done
```

전체 테스트:

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

## 시나리오

| 시나리오 | 검증 내용 |
|---|---|
| S1 | 네 로봇 정상 완료 |
| S2 | 집기 실패 확인 후 변형 재시도 |
| S4a/S4b | 같은 단절·가림 조건에서 적층 완료와 미완료 |
| S4c/S4d | 같은 단절·가림 조건에서 토크 체결 완료와 미완료 |
| S5 | MF 통신 단절 중 HT 실패, 작업 미루기, 조작자 처리 |
| S6 | 응답 성공·관측 실패 후 조작자 이관 |
| X1 | 측정 오차 경계에서 정당한 모름 |
| X2 | 로봇은 실패라고 했지만 실제 결과는 관측된 경우 |
| X3/X4 | 미수신 명령과 실행 중 명령의 재연결 처리 |
| X5/X6 | 계속 가려진 대상과 유실된 시야 확보 명령 |
| X7 | P1과 P2 티켓이 한 명의 조작자를 동시에 요청 |

S4a/S4b와 S4c/S4d는 같은 장애 조건에서 실제 결과만 바꾼 쌍입니다. 저널 응답 전까지 상위 시스템 로그가 같고, 재연결 후 새 관측에서 흐름이 갈라지는지 확인합니다.

## 판정과 복구

```text
post 참
  → DONE

post 거짓 + pre 참
  → RETRYABLE

post 거짓 + pre 거짓
  → CHANGED

관측 불가 또는 측정 경계
  → UNCLEAR
```

로봇 응답과 관측 결과를 조합해 V 규칙을 만들고, 이후 A 규칙으로 조치를 선택합니다.

```text
SUCCEEDED + DONE       → V1 성공
FAILED + DONE          → V3 결과 확인, 재실행하지 않음
FAILED + RETRYABLE     → V4 확인된 실패, 재시도
SUCCEEDED + CHANGED    → V2 응답·관측 불일치, 조작자 이관
응답 + UNCLEAR         → V6/V7 보류 또는 이관
```

통신이 끊기면 heartbeat 누락으로 링크를 감지합니다. 링크 복구 후에는 Journal을 조회합니다.

```text
NOT_RECEIVED → 같은 cmd_id 재전송
RUNNING      → 완료 응답 대기
SUCCEEDED    → 저장 응답 사용, 새 관측으로 판정
FAILED       → 저장 응답 사용, 새 관측으로 판정
```

## 로그

### `events.jsonl`

상위 시스템의 로그입니다.

- `CMD`: 보낸 명령
- `RESP`: 로봇 응답
- `VERDICT`: post/pre와 V 규칙
- `ACTION`: 재시도·보류·재개·이관
- `TICKET`: 조작자 티켓
- `DISPATCH`: 네 도메인의 유지·보류·재배정 판단
- `LINK`, `HB_MISS`: 링크 상태
- `QUERY`, `JOURNAL`: Journal 조회와 응답

### `truth.jsonl`

실행기만 기록하는 실제 상태 로그입니다.

- 초기 세계 상태
- Skill 효과
- Fault
- 실제 링크 단절
- 가림
- 조작자 효과
- 최종 세계 상태

상위 시스템은 이 파일을 읽지 않습니다.

### `audit.json`

사후 검증 결과입니다. 판정·재시도·링크·조작자·증거·최종 상태를 실제 상태와 비교합니다.

## 웹 콘솔

```powershell
.\.venv\Scripts\python.exe -m fleet console --open
```

브라우저에서 `http://127.0.0.1:8765/`를 엽니다.

- 운영 화면: 상위 시스템의 관측·판단·조치 기록 재생
- 사후 검증 화면: 실행 후 실제 상태와 검증 결과
- 네 로봇 상태 카드와 조작자 티켓
- 공통 시간축 타임라인
- 선택한 이벤트 상세와 센서 근거

실행 하나를 서버 없이 열 수 있는 HTML로 내보냅니다.

```powershell
.\.venv\Scripts\python.exe -m fleet console --export runs/s5_concurrent
```

## Isaac Sim 리플레이

Isaac Sim은 판단 실행기가 아니라 실행 후 리플레이 뷰어입니다.

기본 도식 리플레이:

```powershell
.\.venv\Scripts\python.exe -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5
```

DexBench 환경을 배경으로 사용하는 리플레이:

```powershell
.\.venv\Scripts\python.exe -m fleet usd runs/s5_concurrent `
  --start 18.5 --end 23.5 `
  --dexbench 'C:\Users\<user>\work\dexbench\assets'
```

DexBench 리플레이는 `runs/s5_concurrent/dexbench/`에 다음을 생성합니다.

```text
replay.usda
rooms.usda
replay_view_18.5-23.5.usda
```

Isaac Sim에서는 `replay_view_...usda`를 엽니다. `/World/Camera`는 네 방 전체, `/World/CloseMF`와 `/World/CloseHT`는 제조·호텔 클로즈업입니다.

리플레이는 `truth.jsonl`의 실제 실행 상태를 보여줍니다. 현재 RB-Y1m 로봇 모델은 고정 자세 메시이며, 관절 IK와 실제 물리 조작은 구현하지 않았습니다.

## 새 작업 추가

기존 Skill을 사용한다면 다음 파일을 추가합니다.

1. `catalog/tasks/<domain>/<ID>.toml`
2. 작업 지시용 work order
3. 초기 상태용 scene
4. 실행할 scenario

검증과 실행:

```powershell
.\.venv\Scripts\python.exe -m fleet validate
.\.venv\Scripts\python.exe -m fleet run scenarios/<new_scenario>.toml
```

새 Skill이 필요할 때만 다음을 추가합니다.

- `catalog/skills.toml`
- `fleet/sim/effects.py`의 상태 효과
- 필요한 센서와 predicate
- 실행기·판정·사후 검증 테스트

## 프로젝트 구조

```text
catalog/
  dexbench.toml       Action과 World 정의
  skills.toml         Skill, pre/post, 증거 센서, 재실행 정책
  sensors.toml        센서 필드, 경로, 주기, 노이즈
  tasks/              작업 정의

scenarios/
  site.toml           로봇·도메인·센서·링크 설정
  work_order.toml     로봇별 작업 순서
  scene.toml          실행기 초기 상태
  s*.toml, x*.toml    과제·추가 검증 시나리오

fleet/
  catalog/            카탈로그 로딩과 검증
  orchestrator/       상위 시스템
  sim/                가상 실행기
  audit/              실행 후 사후 검증
  replay/             USD 리플레이 생성
  console/            기록 재생 웹 콘솔
  protocol.py         메시지 계약
  run.py              실행 조립 지점

tools/
  dexbench_assets.py  DexBench 에셋 다운로드
  usd_check.py        USD 구조·시간축 검사
  isaac_render.py     Isaac Sim 헤드리스 렌더
  frames_check.py     렌더 프레임 시간·링크 검사
```

## 범위와 한계

구현한 범위:

- 네 로봇의 동시 작업 운영
- 응답·관측 기반 판정
- 재시도·재연결·Journal·가림 복구
- 조작자 한 명의 우선순위와 작업 이관
- 독립 사후 검증과 결정성
- 웹 콘솔과 USD 리플레이

현재 범위 밖:

- 실제 VLA 또는 imitation learning 정책
- 실제 RGB 카메라 인식
- IK와 관절 궤적 제어
- force control과 실제 접촉 동역학
- ROS2 또는 실제 로봇 driver 연결

실제 DexBench simulator나 로봇을 연결할 때는 `Command`, `Response`, `Observation`, `Journal` 계약 뒤의 실행기만 교체하는 구조를 목표로 합니다.

## 참고 문서

- [docs/architecture.md](docs/architecture.md): 아키텍처와 단계별 진행
- [docs/decisions.md](docs/decisions.md): 설계 결정과 근거
- [docs/stage-5.md](docs/stage-5.md): 동시 운영과 조작자
- [docs/stage-6.md](docs/stage-6.md): 사후 검증과 재현성
- [docs/stage-7.md](docs/stage-7.md): 웹 콘솔
- [docs/stage-8.md](docs/stage-8.md): Isaac Sim 리플레이와 영상

## 제출 시 설명

이 프로젝트는 저수준 조작 정책보다 **관측 기반 상위 감독제어와 장애 복구**를 구현한 과제입니다. Isaac Sim 장면은 실행기 기록을 보여주는 사후 리플레이이며, 상위 시스템은 실행기 내부 실제 상태를 판단에 사용하지 않습니다.