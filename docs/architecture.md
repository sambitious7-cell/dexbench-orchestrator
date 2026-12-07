# 아키텍처

구현 전에 그린 설계도입니다. 단계를 진행하면서 고칩니다.
표시: ✅ 구현됨 · ⏭ 다음 단계 · ⬜ 예정. 설계 결정과 이유는 [`decisions.md`](decisions.md)에 있습니다.

## 1. 과제를 한 문장으로

로봇 네 대가 각자 작업을 하는 동안, 상위 시스템 하나가 **로봇 응답과 관측만으로** 작업이 끝났는지 판정합니다. 통신이 끊기거나 관측이 막히면 **보류·재시도·재계획·조작자 이관·재개** 중 하나를 고릅니다.

## 2. 전체 구조

```mermaid
flowchart TB
    subgraph INPUT["입력"]
        CAT["작업 카탈로그 ✅<br/>catalog/"]
        WO["작업 지시<br/>로봇별 작업 목록"]
        SCN["장면 · 장애 주입<br/>scenarios/"]
    end

    subgraph ORCH["상위 시스템 · fleet.orchestrator"]
        ORC["계획 · 로봇별 실행 루프 ×4 · 판정 · 재조정 · 동시 운영"]
    end

    subgraph PROTO["메시지 계약 · fleet.protocol"]
        MSG["명령 · 응답 · 하트비트 · 관측 · 저널 조회 · 조작자 티켓"]
    end

    subgraph SIM["가상 실행기 · fleet.sim"]
        EXE["로봇 ×4 · 실제 세계 상태 · 센서 · 장애 주입 · 원격 조작자"]
    end

    subgraph AFTER["실행이 끝난 뒤"]
        AUD["사후 검증기 · fleet.audit<br/>판정이 맞았는지 채점"]
        VIZ["웹 콘솔 · fleet.console<br/>같은 시간축 기록 재생"]
        USD["USD 리플레이 · fleet.replay<br/>Isaac Sim 영상 (실제 상태)"]
    end

    CAT --> ORC
    CAT --> EXE
    WO --> ORC
    SCN -->|"실행기만 읽음"| EXE
    ORC <-->|"메시지만 오감"| MSG
    MSG <--> EXE
    ORC -->|"events.jsonl"| AUD
    EXE -->|"truth.jsonl"| AUD
    ORC -->|"events.jsonl (운영 탭)"| VIZ
    AUD -->|"audit.json (사후 검증 탭)"| VIZ
    EXE -->|"truth.jsonl 요약 (사후 검증 탭만)"| VIZ
    EXE -->|"truth.jsonl"| USD
```

| 구성 | 위치 | 하는 일 | 상태 |
|---|---|---|---|
| 작업 카탈로그 | `catalog/`, `fleet/catalog/` | DexBench 분류, 스킬 등록부, 작업 정의 12개, 검증기 | ✅ |
| 메시지 계약 | `fleet/protocol.py` | 상위 시스템과 실행기가 주고받는 메시지의 형식 | ✅ Command·Response·Heartbeat·Observation·JournalQuery·JournalEntry·OperatorRequest·OperatorReport |
| 상위 시스템 | `fleet/orchestrator/` | 계획, 로봇별 실행 루프, 판정, 재조정, 동시 운영 (§3) | ✅ 계획·실행 루프·관측 상태·판정 V1~V7/T1~T3·조치 A1~A9·재시도·티켓·링크 감시·저널 재조정·시야 확보·재개 확인·미루기(R1)·조작자 데스크·조작자 뒤 확인(O2/O3)·디스패처 기록 |
| 가상 실행기 | `fleet/sim/` | 로봇 4대, 실제 세계 상태, 센서, 장애 주입, 원격 조작자 (§4) | ✅ 세계·로봇·저널 조회·센서·네트워크·스킬 결과 장애·링크 단절·가림·스크립트 조작자 |
| 조립 지점 | `fleet/run.py` | 시나리오를 나눠 양쪽에 넘기고 가상 시간을 진행. 두 패키지를 함께 import하는 유일한 곳 | ✅ |
| 사후 검증기 | `fleet/audit/` | 실행 후 판정을 실제 상태와 대조 | ✅ 실제 상태 재구성·판정·모름의 정당성·재개·조작자 확인·재실행·링크 규칙 재계산·기준 시각(since) 재계산·규칙·판단 입력·최종 상태·신선도·기대 결과, `audit.json` |
| 재현성 | `fleet/repro.py` | 다른 해시 시드의 자식 프로세스로 다시 실행, 기록한 해시(`scenarios/expected.sha256`)와 비교 | ✅ |
| 웹 콘솔 | `fleet/console/` | 로그를 읽어 4대의 상태 카드·타임라인·이벤트 상세를 보여 주는 기록 재생 화면 (표준 라이브러리 http.server + 정적 HTML/JS/SVG) | ✅ 운영 탭(카드, 타임라인, 이벤트, 이벤트 상세, 조작자), 사후 검증 탭(사후 검증 결과, 실제 상태 타임라인), 기존 명령 버튼, 실행별 HTML 내보내기 |
| USD 리플레이 | `fleet/replay/`, `tools/` (선택) | 실행기 기록(truth.jsonl)으로 장면을 USD 텍스트로 씀(표준 라이브러리). 확인과 렌더는 Isaac Sim의 Python으로 `tools/`에서 | ✅ 데이터(10 tcps)·보기(30 tcps) 레이어, `python -m fleet usd`, `usd_check`, `isaac_render`(패스 트레이싱), `frames_check`. DexBench 네 방 배경과 RB-Y1m 로봇 모양(`--dexbench`, `dexbench.toml`, 자산은 `tools/dexbench_assets.py`로 받아 참조만, 관절·물리는 끔) |

시나리오 파일은 둘로 나뉩니다. **작업 지시**는 상위 시스템이 받고, **장면·장애 주입**은 실행기만 받습니다. 상위 시스템은 지금 어떤 시나리오가 재현되는지 모릅니다.

## 3. 상위 시스템 내부

```mermaid
flowchart LR
    WO["작업 지시"] --> PLAN["계획기<br/>작업 정의 → 단계"]
    PLAN --> RLOOP["로봇별 실행 루프 ×4<br/>단계 체크포인트 · 미루기(R1)"]
    RLOOP -->|"명령"| CTRL_OUT(("제어 채널"))
    CTRL_IN(("제어 채널")) -->|"응답"| RLOOP
    CTRL_IN -->|"하트비트"| LINKMON["링크 감시"]
    LINKMON -->|"DOWN / UP"| RLOOP
    DATA_IN(("데이터 채널")) -->|"관측"| BEL["관측 상태<br/>관측으로만 갱신"]
    BEL --> VER["판정기<br/>응답 + pre/post 술어"]
    RLOOP <-->|"판정 요청 / 판정과 근거"| VER
    RLOOP <-->|"재연결 후 상태 맞추기"| REC["재조정기<br/>저널 조회 · 시야 확보"]
    RLOOP -->|"티켓"| DESK["조작자 데스크<br/>1명 · P1 > P2 · 선점 없음"]
    DESK <-->|"요청 / 보고"| OP_CH(("조작자 채널"))
    DESK -->|"배정 · 완료 보고 → 관측 확인 O2"| RLOOP
    RLOOP --> DISP["디스패처<br/>유지 · 보류 · 재배정과 근거"]
    DESK --> DISP
    DISP -->|"DISPATCH"| EVLOG[("events.jsonl")]
    RLOOP --> EVLOG
```

| 모듈 (예정 파일) | 하는 일 | 과제 요구 |
|---|---|---|
| `planner.py` | 작업 지시(작업 ID + 인자)를 단계·인자·순서로 바꿈. `fleet.catalog.expand_steps`를 씀 | R15 |
| `robot_loop.py` | 로봇마다 단계 상태 기계(§8), 명령 발행, 응답 처리, 재시도 예산 | R12, R17 |
| `belief.py` | 관측에서 만든 물체별 최신 상태. 값, 보였는지, 관측 시각 | R7 |
| `evaluate.py`, `verifier.py` | 술어를 참·거짓·모름·대기로 평가(측정 오차 구간 반영)하고, 관측 결과 → 판정(V) → 조치(A)를 정함 (§9) | R16 |
| `link.py` | 받은 시각 기준 하트비트 누락 1~3과 DOWN(마지막 수신 + 1.6초), 시작 유예, 다시 오면 UP | R10 |
| `recovery.py` + `robot_loop.py` | 재연결 후 저널 조회(J1~J3) → 시야 확보(C1) → 새 관측으로 판정 → 재개 확인(A8·A9) | R17 |
| `dispatcher.py` | 네 대의 판단(유지 K1, 보류 H1·H2, 재배정 R1·R2)과 근거를 상위 시스템 상태에서 계산. 예외가 생긴 틱마다 `DISPATCH`로 기록. 미루기와 작업 경계 넘김은 `robot_loop.py` | R19, R20 |
| `operator_desk.py` | 조작자 1명, 한 번에 티켓 하나. P1 > P2 > 열린 순, 링크 UP이고 로봇이 기다릴 때만 배정, 선점 없음 | R13, R17 |
| `log.py` | 모든 사건을 가상 시각과 함께 기록 | R18, R21 |

**관측 상태가 핵심입니다.** 상위 시스템이 세계를 아는 경로는 관측뿐이고, 관측 상태는 관측 메시지로만 갱신됩니다. 명령을 보냈다고, 로봇이 완료라고 답했다고 바뀌지 않습니다. 그래서 술어 평가에 "모름"이 생기고, 모름을 거짓과 구분해 불명을 실패로 몰지 않습니다.

## 4. 가상 실행기 내부

```mermaid
flowchart LR
    CTRL(("제어 채널")) -->|"명령"| ROB["로봇 ×4<br/>스킬 진행 · 명령 저널"]
    ROB -->|"응답 · 하트비트"| CTRL
    ROB -->|"스킬 효과"| WORLD["실제 세계 상태"]
    FAULT["장애 주입<br/>시나리오 스크립트"] -->|"결과 바꾸기"| ROB
    FAULT -->|"링크 끊기"| CTRL
    FAULT -->|"가림"| SENS
    WORLD --> SENS["센서 모델<br/>카메라 · 공구 기록 · 고유수용"]
    SENS -->|"관측"| DATA(("데이터 채널"))
    OPCH(("조작자 채널")) -->|"티켓"| OPR["원격 조작자<br/>정해진 스크립트"]
    OPR -->|"원격 조작 결과"| WORLD
    WORLD --> TLOG[("truth.jsonl")]
```

| 모듈 (예정 파일) | 하는 일 |
|---|---|
| `world.py` | 물체의 위치·상태·측정값. 상위 시스템은 볼 수 없음 |
| `robot.py` | 스킬을 접근 → 작업 → 후퇴로 진행. 명령 저널에 `cmd_id`별 결과를 남기고 같은 ID는 한 번만 실행. 링크가 끊기면 진행 중인 동작 단위를 마치고 그 자세로 정지 |
| `skills.py` | 스킬 결과 모델. 성공이면 스킬의 post 술어를 세계 상태에 적용하고, 실패·부분 결과는 장애 주입이 정함 (D-10 제안) |
| `sensors.py` | 세계 상태를 관측으로 바꿈. 팔에 가린 물체는 "안 보임", 측정 노이즈는 seed를 고정한 난수 |
| `channel.py` | 지연, 단절, 재연결 후 재전송 |
| `faults.py` | 시나리오의 장애 스크립트 실행: 링크 단절, 가림, 스킬 결과 바꾸기 |
| `operator.py` | 원격 조작자. 티켓을 받으면 정해진 시간 뒤 정해진 결과를 냄 |

## 5. 한 틱에 일어나는 일

가상 시간 0.1초마다 아래 순서로 한 번씩 돕니다. 모든 단계는 로봇 ID 순서로 처리하고 벽시계 시간은 쓰지 않습니다. 그래서 같은 시나리오와 seed면 로그가 바이트 단위로 같습니다 (R14).

```mermaid
flowchart LR
    TICK0["틱 t"] --> TF["1 장애 주입"] --> TC["2 채널 전달"] --> TR["3 로봇 진행"] --> TS["4 센서 관측"] --> TO["5 상위 시스템 처리"] --> TL["6 로그"] --> TICK1["틱 t + 0.1 s"]
```

## 6. 판단 입력 제한을 지키는 방법

| 정보 | 상위 시스템 | 실행기 | 사후 검증기 |
|---|---|---|---|
| 작업 카탈로그 | 읽음 | 읽음 | 읽음 |
| 작업 지시 | 읽음 | — | 읽음 |
| 장면, 장애 주입, 시나리오 이름 | **못 읽음** | 읽음 | 읽음 |
| 시나리오의 기대 결과 `[expect]` | **못 읽음** | **못 읽음** | 읽음 |
| 세계 상태 | **못 읽음** (관측으로만 앎) | 가짐 | 실행 후 `truth.jsonl`로 다시 만듦 |
| 응답, 하트비트, 관측, 저널 | 받음 | 보냄 | 실행 후 `events.jsonl`로 읽음 |
| 상대 쪽 코드 | import 안 함 | import 안 함 | 양쪽 다 import 안 함 |

확인 방법:
1. `tests/test_boundaries.py`: 상위 시스템이 실행기·사후 검증기를, 실행기가 상위 시스템을, 사후 검증기가 어느 쪽이든 import하면 실패 ✅
2. 조립 지점이 시나리오를 나눠 넘김: 상위 시스템에는 카탈로그·배치·작업 지시만 ✅ (`tests/test_run_s1.py`가 `events.jsonl`에 시나리오 이름·seed가 없음을 확인)
3. 로그 분리: 상위 시스템은 `events.jsonl`, 실행기는 `truth.jsonl` ✅
4. 사후 검증기가 두 로그를 합쳐 판정이 맞았는지 채점하고, `events.jsonl`에 장애 정보가 없음도 실행마다 확인 ✅ ([`stage-6.md`](stage-6.md))
5. 웹 콘솔의 운영 탭은 상위 시스템의 로그만 받고, 실제 상태는 사후 검증 탭을 열 때만 따로 받음. 콘솔은 판단 모듈·실행기·사후 검증의 검사 모듈을 import하지 않음. 머리글에 운영 화면·사후 검증 화면을 표시 ✅ ([`stage-7.md`](stage-7.md))
6. USD 리플레이는 실행이 끝난 뒤 실행기 기록만 그리고, 상위 시스템·실행기·조립 지점·콘솔을 import하지 않음(사후 검증기의 실제 상태 재구성만 씀). 영상에서는 "실행기 리플레이 (실행 후, 실제 상태)"로 표시 ✅ ([`stage-8.md`](stage-8.md))

## 7. 메시지 계약 (제안, 단계 2에서 확정)

| 메시지 | 방향 | 채널 | 내용 |
|---|---|---|---|
| `Command` | 상위 → 로봇 | 제어 | `cmd_id`, 로봇, 작업, 단계 번호, 스킬, 인자 |
| `Response` | 로봇 → 상위 | 제어 | `cmd_id`, 상태(ACCEPTED · SUCCEEDED · FAILED), 실패 이유, 로봇 자체 신호(그리퍼 폭, 공구 토크 등) |
| `Heartbeat` | 로봇 → 상위 | 제어 | 로봇, 순번. 0.5초마다 |
| `JournalQuery` / `JournalEntry` | 상위 ↔ 로봇 | 제어 | `cmd_id`의 처리 상태(NOT_RECEIVED · RUNNING · SUCCEEDED · FAILED)와 저장된 최종 응답. 세계 변경은 담지 않음 |
| `Observation` | 센서 → 상위 | 데이터 | 센서, 물체별 값과 보였는지, 측정값 |
| `OperatorRequest` / `OperatorReport` | 상위 ↔ 조작자 | 조작자 | 요청: 티켓, 목표 상태(`goal_kind`, 술어), 요청 조치, 하면 안 되는 것. 보고: STARTED · DONE · UNABLE, 메모. 티켓 전체(시도 이력, 최근 관측, 재개 조건)는 `TICKET` 이벤트에 남음 |

명령·응답·하트비트를 관측과 다른 채널로 보내는 이유는, 관측 데이터가 많아져도 하트비트와 명령이 밀리지 않게 하기 위해서입니다.

## 8. 상태 기계

### 8-1. 단계 하나의 상태

작업은 여러 단계로 펼쳐지고, 단계마다 아래 상태를 가집니다. 이 체크포인트가 중복 실행 방지의 첫 번째 층입니다. `IN_FLIGHT`인 단계는 다시 보내지 않고, 재시도는 판정이 허용할 때만 새 cmd_id로, 재전송은 저널이 "받지 못함"이라고 할 때만 같은 cmd_id로 보냅니다. 링크 DOWN은 단계 상태가 아니라 로봇 모드(`LINK_HOLD`, §8-2)로 다룹니다. 조작자의 완료 보고는 관측으로 확인한 뒤에만 단계 상태를 바꿉니다(O2).

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> IN_FLIGHT: 명령 전송 (새 cmd_id, 시도 번호, 변형). 재연결 뒤 첫 명령은 재개 확인 A8 통과 후
    IN_FLIGHT --> VERIFYING: 최종 응답, 또는 재연결 뒤 저널의 저장된 응답 (J3)
    IN_FLIGHT --> PENDING: 재연결 뒤 저널 NOT_RECEIVED → 같은 cmd_id 재전송 (J1)
    IN_FLIGHT --> IN_FLIGHT: 저널 RUNNING → 최종 응답 대기 (J2)
    VERIFYING --> CLEARING: 대상이 가려짐 → 시야 확보 (C1, 시도당 한 번)
    CLEARING --> VERIFYING: 시야 확보 응답 → 그 이후 관측으로 다시 판정
    VERIFYING --> DONE: DONE → A1 (V1, V3)
    VERIFYING --> PENDING: RETRYABLE → A2, 또는 UNCLEAR·SAFE → A5
    VERIFYING --> ESCALATED: A3 · A4 · A6 (티켓)
    PENDING --> ESCALATED: 재개 확인 실패 A9 (티켓)
    ESCALATED --> DONE: 조작자 DONE + 보고 뒤 post 관측 참 (O2)
    ESCALATED --> PENDING: 시작 조건 티켓(A9): 조작자 DONE + pre 관측 참 (O2)
    ESCALATED --> ESCALATED: 보고 뒤에도 관측으로 확인 안 됨 → 새 P1 티켓 (O3)
    DONE --> [*]
```

### 8-2. 로봇 하나의 모드

작업 상태와 로봇 모드는 따로 둡니다. 한 작업이 조작자를 기다리는 동안에도 로봇은 다른 작업을 할 수 있습니다 (S5의 재배정).

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> AUTO: 작업 배정
    AUTO --> IDLE: 큐가 빔
    AUTO --> LINK_HOLD: 링크 DOWN (L1): 명령·조회 금지, 마감 정지
    LINK_HOLD --> AUTO: 링크 UP (L2): 저널 조회·재판정, 첫 작업 명령 전 재개 확인 (A8)
    AUTO --> HOLD: 이관 P1, 또는 P2인데 먼저 할 독립 작업 없음 (H2)
    AUTO --> AUTO: 이관 P2 + 독립 작업 → 미루고 다음 작업 먼저 (R1)
    AUTO --> HOLD: 미룬 다음 작업이 끝난 작업 경계 → 미룬 작업을 넘김 (H2)
    HOLD --> TELEOP: 조작자 배정 (O1): 조작자 비어 있음 · 링크 UP
    TELEOP --> AUTO: 조작자 DONE → 목표 상태를 관측으로 확인 (O2, 아니면 O3 → HOLD) → 첫 작업 명령 전 A8
    TELEOP --> HOLD: 조작자 UNABLE (O4): 현장 확인까지 정지
```

모드는 `IDLE`, `AUTO`(재조정, 미룬 작업 대신 하는 다음 작업, 조작자 뒤 확인 포함), `LINK_HOLD`, `HOLD`, `TELEOP`입니다. `TELEOP` 동안 상위 시스템은 그 로봇에 명령을 보내지 않습니다.

## 9. 판정 흐름 (단계 3에서 확정, `fleet/orchestrator/verifier.py`)

결과는 관측이 정하고, 응답은 결과가 관측되지 않을 때의 근거와 진단 정보입니다. 판정은 세 단계입니다.

```mermaid
flowchart TD
    RESP["최종 응답 SUCCEEDED · FAILED<br/>(재연결 뒤에는 저널의 저장된 응답, J3)"] --> EVAL["증거 센서의 새 관측으로<br/>post · pre 평가 (측정 오차 구간 반영)"]
    EVAL --> OUT{"관측 결과"}
    OUT -->|"post 참"| DONE["DONE"]
    OUT -->|"post 거짓 · pre 참"| RETRYABLE["RETRYABLE"]
    OUT -->|"post 거짓 · pre 거짓"| CHANGED["CHANGED"]
    OUT -->|"그 밖, 마감까지 안 풀림"| UNCLEAR["UNCLEAR"]
    DONE --> A1["A1 진행 (V1, 응답 FAILED면 V3: 다시 실행 안 함)"]
    RETRYABLE --> BUDGET{"남은 재시도"}
    BUDGET -->|"있음"| A2["A2 재시도: 새 cmd_id, 다음 변형"]
    BUDGET -->|"없음"| A3["A3 이관 P2"]
    CHANGED --> A4["A4 이관 P1<br/>재개 지점 없음 (D-26)"]
    UNCLEAR --> SAFE{"SAFE이고 재시도 남음?"}
    SAFE -->|"예"| A5["A5 재시도"]
    SAFE -->|"아니오"| A6["A6 이관 P1<br/>(가려졌으면 그 전에 시야 확보 C1 한 번)"]
```

| 응답 \ 결과 | DONE | RETRYABLE | CHANGED | UNCLEAR |
|---|---|---|---|---|
| SUCCEEDED | V1 CONFIRMED_SUCCESS | V2 SUCCESS_NOT_OBSERVED | V2 SUCCESS_NOT_OBSERVED | V7 SUCCESS_UNVERIFIED |
| FAILED | V3 FAILURE_NOT_OBSERVED | V4 CONFIRMED_FAILURE | V5 STATE_CHANGED | V6 FAILURE_UNVERIFIED |

| 결과 | SAFE | VERIFY_FIRST | NEVER_BLIND |
|---|---|---|---|
| DONE | A1 진행 | A1 진행 | A1 진행 |
| RETRYABLE | A2 재시도 / A3 이관 P2 | 같음 | 같음 |
| CHANGED | A4 이관 P1 (재개 지점 없음) | A4 이관 P1 (재개 지점 없음) | A4 이관 P1 |
| UNCLEAR | A5 재시도 / A6 이관 P1 | A6 이관 P1 | A6 이관 P1 |

작업 판정은 T1(성공 조건 참), T2(거짓), T3(마감까지 모름)이고 T2·T3은 A7 이관 P1입니다. 로그의 판정 줄에 V 규칙 ID와 결과, 조치 줄에 A 규칙 ID가 남아, 리뷰어가 로그 한 줄을 이 표의 한 칸으로 추적할 수 있습니다 (R16, R18).

## 10. 시퀀스

### 10-1. 정상 단계 (S1)

```mermaid
sequenceDiagram
    autonumber
    participant O as 상위 시스템
    participant R as 물류 로봇 (실행기)
    participant C as 고정 카메라 (실행기)
    O->>R: Command cmd=LG-0007 place(box_31 → conveyor_1.infeed)
    R-->>O: Response ACCEPTED
    Note over R: 접근 → 놓기 → 후퇴
    R-->>O: Response SUCCEEDED, 그리퍼 열림
    C-->>O: Observation box_31 @ conveyor_1.infeed, 보임
    Note over O: post 술어 at(box_31, conveyor_1.infeed) 참, hand_empty 참 → V1 CONFIRMED_SUCCESS
    O->>R: Command 다음 단계
```

### 10-2. 통신 단절과 재조정 (S4c: 끊긴 동안 체결이 끝난 경우)

```mermaid
sequenceDiagram
    autonumber
    participant O as 상위 시스템
    participant R as 제조 로봇 (실행기)
    participant T as 공구 컨트롤러 (실행기)
    participant C as 고정 카메라 (실행기)
    O->>R: Command cmd=MF-0042 fasten.torque(S4, 1.2 N·m)
    Note over O,R: 직후 링크 단절 (장애 주입)
    R--xO: 하트비트 끊김
    Note over O: 하트비트 3회 누락 → 링크 DOWN → 단계 UNKNOWN, 로봇 HOLD
    C-->>O: Observation S4 안 보임 (팔이 가림) → V7 UNKNOWN
    Note over R,T: 로봇은 진행 중인 체결을 마치고 그 자세로 정지, 저널에 결과 기록
    Note over O,R: 링크 복구
    R-->>O: 하트비트 재개 → 링크 UP
    O->>R: Command MF-0042 재전송 (전송 계층은 at-least-once)
    R-->>O: Response SUCCEEDED, 저장된 결과 (같은 cmd_id는 다시 실행하지 않음)
    O->>R: JournalQuery MF-0042
    R-->>O: JournalEntry SUCCEEDED, 토크 1.25 N·m
    O->>R: Command cmd=MF-0043 retract_to_view
    R-->>O: Response SUCCEEDED
    C-->>O: Observation S4 보임, seated
    T-->>O: Observation S4 torque_nm 1.25
    Note over O: post 참 → V1 CONFIRMED_SUCCESS, 재체결 없음 → 다음 작업
```

S4d(끊긴 동안 0.70 N·m에서 멈춘 경우)는 5번 재전송까지 같고, 6번 응답과 8번 저널이 ABORTED와 0.70 N·m을 돌려줍니다. 토크가 범위 밑이므로 `fasten.torque`의 `VERIFY_FIRST` 정책에 따라 **S4 한 개만** 새 `cmd_id`로 다시 체결합니다. S1~S3은 이미 `DONE`이라 건드리지 않습니다. 두 로그가 재연결 전까지 같고 재연결 후 관측에서 갈라지는 것이, 상위 시스템이 시나리오가 아니라 증거로 판단한다는 증거입니다.

## 11. 시나리오 지도

| 시나리오 | 대상 | 주로 쓰는 구성 | 구현 단계 |
|---|---|---|---|
| S1 정상 완료 | 4대 전체 | 계획기, 실행 루프, 판정기 V1 | 2 |
| S2 확인된 실패 | RT-1 `pick.constrained` | V4 (RETRYABLE) → A2 변형 재시도 → V1 | 3 ✅ |
| S6 응답 성공·관측 실패 | RT-3 `affix.label` | V2 (CHANGED) → `NEVER_BLIND` → A4 티켓 P1 → 조작자 → O2 → 재개 | 3·5 ✅ |
| X1 측정 오차 경계 (추가) | MF-2 `fasten.torque` S4 | V7 (UNCLEAR) → `VERIFY_FIRST` → A6 티켓 P1, 재체결 없음 → 조작자 → O2 | 3·5 ✅ |
| X2 응답 실패·관측 성공 (추가) | LG-1 `place` | V3 → A1 진행, 다시 실행 안 함 | 3 ✅ |
| S4a·S4b 불명 → 복구 | LG-3 `stack` (상자 위치로 확인) | L1 → L2 → J3 → C1 → V1 / V4 → A8, 쌓기 단계만 재시도 | 4 ✅ |
| S4c·S4d 불명 → 복구 | MF-2 `fasten.torque` (토크로 확인) | L1 → L2 → J3 → 새 토크 관측 → V1(C1 후) / V4 → A8, 그 나사만 재체결 | 4 ✅ |
| X3 명령 유실 (추가) | RT-3 `affix.label` | J1 → A8 → 같은 cmd_id 재전송, 실행 1번 | 4 ✅ |
| X4 실행 중 재연결 (추가) | HT-2 `reshape.fold` | J2 → 최종 응답 대기 | 4 ✅ |
| X5 시야 확보 실패 (추가) | LG-3 `stack` | C1 → 여전히 가려짐 → V7 → A6 → 조작자 → O2 | 4·5 ✅ |
| S5 동시 발생 | MF-2 불명(S4c) 중 HT-1 집기 2회 실패 | MF H1 · HT V4 → A2 → A3 P2 → R1(HT-3 먼저) → 작업 경계에서 조작자(R2) → O2 → A8 | 5 ✅ |
| X6 시야 확보 명령 유실 (추가) | MF-2 `retract_to_view` | J1 → 단계 재개 확인 없이 같은 cmd_id 재전송 → V1 | 5 ✅ |
| X7 조작자 경합 (추가) | S5 + MF 나사가 끝까지 가려짐 | MF A6 P1 먼저 배정, HT는 작업 경계에서 대기(H2), 선점 없음 | 5 ✅ |

## 12. 검증은 세 층

| 층 | 언제 | 확인하는 것 | 구현 |
|---|---|---|---|
| 1. 카탈로그 검증 | 실행 전 | 작업 정의가 과제 조건과 형식을 지키는가 | `python -m fleet validate` ✅ |
| 2. 판정 | 실행 중 | 단계마다 응답과 관측으로 실제로 끝났는가 | `verifier.py` ✅ |
| 3. 사후 검증 | 실행 후 | 판정이 실행기의 실제 상태와 맞았는가, 모름이 정당했는가, 중복 실행이 없었는가 | `fleet/audit/` ✅ |

한 층이 놓친 것을 다음 층이 잡습니다. 작업 정의가 맞아도 실행 중 관측이 막히면 판정이 보류하고, 판정이 틀렸다면 사후 검증이 잡습니다. 판정이 맞았는지는 상위 시스템 스스로 말할 수 없으므로, 실제 상태를 볼 수 있는 별도 층이 채점합니다.

## 13. 확장 지점

경계만 분명히 두고, 지점마다 구현은 하나만 만듭니다.

| 확장 지점 | 지금 구현 | 바꿔 끼울 수 있는 것 | 그대로인 것 |
|---|---|---|---|
| 실행기 (메시지 계약 뒤) | CPU 가상 실행기 | DexBench 시뮬레이션 환경, 실제 로봇 드라이버 | 상위 시스템 코드 |
| 관측 원천 | 센서 모델 (가림, 노이즈) | 카메라 인지 모델, 학습된 성공 판정기 | 판정 규칙 |
| 스킬 | 결과 모델 (post 적용, D-10) | 학습된 정책(VLA) 호출 | 작업 정의 형식 |
| 작업 배정 정책 | 우선순위 규칙 | 최적화 기반 배정 (여러 로봇이 작업을 나눠 갖는 현장) | 로봇별 실행 루프 |

## 14. 단계별 진행

단계마다 같은 순서로 갑니다: ① 설계 메모(무엇을, 왜) → ② 함께 검토 → ③ 구현 → ④ 테스트와 실행 결과 확인 → ⑤ [`decisions.md`](decisions.md) 갱신 → ⑥ 커밋.

| 단계 | 목표 | 만들 것 | 과제 요구 | 끝났다는 기준 |
|---|---|---|---|---|
| 0 ✅ | 저장소, 회사 정보 차단, 전용 venv | `.gitignore`, `.gitattributes`, 로컬 훅, `.venv` | R26 | 차단 훅 시험 10건 통과 |
| 1 ✅ | 작업 카탈로그와 검증 | `catalog/`, `fleet/catalog/`, 테스트 32개 | R2~R5 | `python -m fleet validate` OK |
| 2 ✅ | 메시지 계약, 실행기, 최소 실행 루프 | `protocol.py`, `site.py`, `jsonlog.py`, `catalog/sensors.toml`, `catalog/predicates.py`, `sim/`(world, effects, robot, sensors, network, executor), `orchestrator/`(planner, belief, evaluate, verifier V1·T1, robot_loop, core, log), `run.py`, 테스트 71개 | R1, R12, R15, R18 | S1: 4대가 작업 12개 완료(61.6초), 단계 37개 V1·작업 12개 T1, 두 번 실행한 로그 해시 같음 |
| 3 ✅ | 판정과 재시도 | `verifier.py`(결과·판정·조치 표), `evaluate.py` 측정 오차 구간, `sim/faults.py`, 재시도(시도 번호·변형·새 cmd_id), 조작자 티켓, 테스트 98개 | R16, R17 | S2, S6, X1, X2 |
| 4 ✅ | 통신 단절과 재조정 | `orchestrator/link.py`, `orchestrator/recovery.py`(재개 지점 = 재계획 함수, D-26), 저널 메시지, 링크 단절·가림 장애, 테스트 130개 | R9, R10, R17 | S4a~d, X3~X5 |
| 5 ✅ | 동시 운영 | `dispatcher.py`, `operator_desk.py`, 미루기·작업 경계 넘김·조작자 뒤 확인(`robot_loop.py`), `sim/operator.py`, 조작자 메시지, 테스트 157개 | R13, R19, R20 | S5, X6, X7, S6·X1·X5 작업 12개 완료 |
| 6 ✅ | 사후 검증과 재현성 | `audit/`(실제 상태 재구성, 이상적인 관측자, 검사 12종, `audit.json`), 시나리오 `[expect]`, `repro.py`(자식 프로세스 재실행, `scenarios/expected.sha256`), `fleet audit`, 테스트 176개 | R7, R11, R14 | 15개 시나리오 사후 검증 통과(틀림 0), 기대 결과 일치, 다른 해시 시드·기록과 해시 같음 |
| 7 ✅ | 웹 콘솔 | 단계 6 리뷰 반영(사후 검증기의 판정표·조치표, 관측값 구간, 기준 사례, 종료 코드), `fleet/console/`(data, jobs, server, export, static), `python -m fleet console`, 테스트 214개 | R19, R21 | 4대 + 조작자 + 링크를 같은 시간축에, 사후 검증 탭에서만 실제 상태 |
| 8 ✅ | Isaac Sim 리플레이 (5초 스모크 테스트) | 단계 7 두 번째 리뷰 반영(사후 검증기의 기준 시각·링크 판정 재계산, 콘솔 화면 표시), `fleet/replay/`(usd, layout.toml), `python -m fleet usd`, `tools/`(usd_check, isaac_render, frames_check), 테스트 227개 | 영상 | S5 18.5~23.5초 150프레임이 모두 자기 t와 실제 링크 상태를 보임 |
| 9 | 제출물 | README, 발표 자료, 영상(이 Windows 노트북에서 웹 콘솔과 Isaac Sim 녹화, D-60), DexBench 방 리플레이(D-59) | R22~R24 | 요구사항 체크리스트 |

## 15. 용어

| 용어 | 뜻 |
|---|---|
| 작업 (task) | 지시 하나로 시작하는 일. 예: RT-1 냉장고 음료 담기 |
| 스킬 (skill) | 실행기가 실행할 수 있는 동작 하나. Action 하나에 속함 |
| 단계 (step) | 작업 안의 스킬 실행 하나. `foreach`가 펼쳐지면 여러 단계 |
| 작업 지시 (work order) | 어느 로봇이 어떤 작업을 어떤 인자로 할지 |
| 명령 · 응답 | 상위 시스템이 로봇에 보내는 지시와, 로봇이 자기 센서로 아는 결과 |
| 관측 | 카메라·공구 컨트롤러 같은 센서가 본 것 |
| 관측 상태 (belief) | 상위 시스템이 관측만으로 만든 세계 상태 |
| 판정 (verdict) | 응답과 관측을 합친 결론. 단계 V1~V7, 작업 T1~T3 |
| 재조정 (reconciliation) | 재연결 후 단계 상태를 증거로 다시 맞추는 일 |
| 이관 (escalation) | 원격 조작자에게 넘기는 일. 티켓을 열고 우선순위 P1(대상이 바뀜·모름) 또는 P2(기다려도 안전)를 붙임 |
| 재배정 (reassignment) | 같은 로봇의 작업 순서를 바꾸거나(R1), 수행 주체를 조작자로 바꾸는 일(R2). 다른 로봇으로 넘기지 않음 |
| 원격 조작 (teleoperation) | 조작자가 로봇을 직접 움직여 목표 상태를 만드는 일. 그동안 상위 시스템은 그 로봇에 명령을 보내지 않음 |
| 저널 (journal) | 로봇이 `cmd_id`별로 남기는 실행 기록 |
