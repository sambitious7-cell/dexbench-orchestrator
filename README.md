# DexBench Orchestrator

휴머노이드 네 대가 DexBench의 네 도메인(리테일, 물류, 제조, 호텔)에서 동시에 일하도록 운영하는 상위 시스템입니다. 로봇마다 작업이 끝났는지 실행 응답과 관측만으로 판정하고, 통신이 끊기거나 관측이 막혔을 때 보류·재시도·재계획·원격 조작자 이관·재개 중 무엇을 할지 결정합니다.

> **진행 상황:** 8단계. 과제 시나리오 S1~S6(S4는 두 쌍: S4a·S4b 상자 위치, S4c·S4d 체결 토크)과 추가 검증 X1~X7이 돌고, 모든 시나리오가 작업 12개를 마칩니다. 동시 발생(S5)에서는 네 대를 각각 유지·보류·재배정하고, 원격 조작자 1명이 티켓을 처리합니다. 실행이 끝나면 사후 검증기가 상위 시스템의 판단을 실제 상태와 대조하고, 15개 시나리오 모두 틀린 판단 없이 통과합니다. 로그는 다른 프로세스에서도 바이트 단위로 같습니다. 웹 콘솔에서 네 대를 같은 시간축으로 재생하고, 실행기 기록으로 그린 USD 리플레이를 Isaac Sim에서 렌더해 시연 영상에 함께 씁니다.
> 설계: [`docs/architecture.md`](docs/architecture.md) · 설계 결정과 이유: [`docs/decisions.md`](docs/decisions.md)

## 실행

Python 3.11 이상이면 되고 외부 패키지는 쓰지 않습니다(`tests/test_dependencies.py`가 확인). 저장소 루트에서 실행합니다.

```
python -m fleet run scenarios/s1_normal.toml   # 시나리오 실행: 실행 이력을 출력하고 runs/s1_normal/에 로그 저장
python -m fleet run scenarios/s1_normal.toml --quiet   # 요약만
python -m fleet run scenarios/s4c_fasten_done.toml --robot MF   # 한 로봇의 이력만 출력 (로그 파일에는 전부 남음)
python -m fleet run scenarios/s5_concurrent.toml --robot "HT,--"   # HT의 이력과 네 도메인 판단(DISPATCH, 로봇 "--")만
python -m fleet run-all               # 모든 시나리오를 실행·사후 검증하고, 다른 프로세스에서 다시 돌려 해시 비교, 기록과 비교
python -m fleet audit runs/x1_torque_at_boundary --all   # 끝난 실행을 다시 사후 검증하고 모든 검사 항목 출력
python -m fleet diff runs/s4c_fasten_done runs/s4d_fasten_not_done   # 두 실행의 로그가 처음 갈라지는 곳
python -m fleet console --open        # 웹 콘솔 http://127.0.0.1:8765/ (기록 재생, 아래 "웹 콘솔")
python -m fleet console --export runs/s5_concurrent   # 실행 하나를 HTML 파일 하나로 (서버 없이 열림)
python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5   # Isaac Sim 리플레이용 USD (아래 "Isaac Sim 리플레이")
python -m fleet validate              # 작업 카탈로그를 과제 조건으로 검사하고 작업 목록 출력
python -m fleet validate --markdown   # 같은 목록을 Markdown 표로 (아래 "현재 카탈로그")
python -m unittest -v                 # 테스트
```

가상환경을 쓰려면 저장소 루트에서 `python -m venv .venv`로 만들고, 그 안의 Python으로 위 명령을 실행합니다. 설치할 패키지는 없습니다.

## 시나리오

모든 시나리오는 네 대가 같은 작업 지시(`work_order.toml`)로 동시에 일하는 중에 장애를 넣습니다. 장애(`[[faults]]`)는 실행기만 읽습니다.

| 파일 | 상황 | 기대하는 판단 |
|---|---|---|
| `s1_normal.toml` | 장애 없음 | 단계 37개 V1, 작업 12개 T1 |
| `s2_confirmed_failure.toml` | RT-1 첫 집기 파지 실패, 음료는 선반에 그대로 | V4 → A2 변형(`alt_grasp`) 재시도 → V1, 작업 12개 완료 |
| `s4a_stack_done.toml` | LG-3 쌓기 명령 직후 링크 15초 단절, 팔이 팰릿 칸을 가림. 끊긴 동안 쌓기 완료 | 저널 SUCCEEDED(J3) → 시야 확보(C1) → V1 → 다음 작업, 다시 쌓지 않음 |
| `s4b_stack_not_done.toml` | S4a와 같은 장애. 끊긴 동안 쌓기 중단, 상자는 손에 | 저널 FAILED(J3) → C1 → V4 → 쌓기 단계만 재시도(집기·운반 생략) |
| `s4c_fasten_done.toml` | MF-2 마지막 나사 체결 직후 링크 20초 단절, 팔이 나사를 가림. 끊긴 동안 체결 완료 | J3 → 새 토크 관측 참, 안착은 가려짐 → C1 → V1 → 드라이버 반납부터 재개 |
| `s4d_fasten_not_done.toml` | S4c와 같은 장애. 끊긴 동안 0.70 N·m에서 멈춤 | J3 → 새 토크 관측 0.70 → V4 → 그 나사만 재체결 |
| `s5_concurrent.toml` | S4c와 같은 MF 단절·가림 중에 HT-1 접시 더미 집기가 2번 실패 | HT의 V4 때 RT·LG 유지(K1), MF 보류(H1), HT 재시도. 재시도도 V4 → A3 P2 → R1: HT-3 먼저 → 작업 경계에서 조작자(R2) → O2 → 운반부터 재개. MF는 재연결 뒤 스스로 재조정, 티켓 없음 |
| `s6_success_not_observed.toml` | RT-3 라벨 부착 응답은 성공, 라벨은 들뜸 | V2(CHANGED) → A4 티켓 P1, 로봇은 재부착 안 함 → 조작자가 눌러 붙임 → O2 → 다음 작업 |
| `x1_torque_at_boundary.toml` | MF-2 마지막 체결이 허용 하한의 측정 오차 범위에서 끝남 | V7(UNCLEAR) → A6 티켓 P1, 로봇은 재체결 안 함 → 조작자가 공칭 토크로 다시 조임 → O2 → 드라이버 반납부터 |
| `x2_failed_but_done.toml` | LG-1 상자 놓기 응답은 실패, 상자는 컨베이어 위 | V3 → A1 진행, 다시 놓지 않음 |
| `x3_command_lost.toml` | RT-3 라벨 부착 명령이 전송 중 유실 | 저널 NOT_RECEIVED(J1) → 시작 조건 확인 → 같은 cmd_id 재전송, 실행 1번 |
| `x4_reconnect_while_running.toml` | HT-2 수건 접기 중 링크 3초 단절 | 저널 RUNNING(J2) → 재전송 없이 최종 응답 대기 |
| `x5_view_stays_blocked.toml` | LG-3 쌓기 후 팰릿 칸이 끝까지 가려짐 | C1 후에도 모름 → V7(UNCLEAR) → A6 티켓, 거짓으로 추정하지 않음 → 조작자가 가림을 치움 → O2 |
| `x6_clear_view_lost.toml` | S4c + 재연결 뒤 시야 확보 명령이 전송 중 유실 | 저널 NOT_RECEIVED(J1) → 작업 단계의 재개 확인 없이 같은 cmd_id로 바로 재전송 → V1 |
| `x7_operator_contention.toml` | S5 + MF 나사가 끝까지 가려짐 | MF의 P1이 먼저 열린 HT의 P2보다 먼저 배정됨. HT는 작업 경계에서 조작자를 기다림(H2), 진행 중인 원격 조작은 빼앗지 않음 |

S4a·S4b, S4c·S4d는 쌍마다 장애 설정(단절 시점·시간, 가림)이 같고 실제 결과만 다릅니다. 상위 시스템의 로그는 재연결 뒤 로봇의 저널 응답 전까지 바이트 단위로 같습니다(`python -m fleet diff`로 확인).

## 구조

```
catalog/
  dexbench.toml          DexBench 분류: Action 16개, 도메인별 World 작업
  skills.toml            스킬 등록부: 실행기가 실행할 수 있는 스킬과 판정에 필요한 정보
  sensors.toml           센서 종류별 보고 필드, 데이터 경로, 주기, 노이즈
  tasks/<domain>/<ID>.toml  작업 정의, 작업 하나에 파일 하나
scenarios/
  site.toml              배치: 로봇 4대, 도메인, 셀마다 설치된 센서, 링크 시간 (양쪽이 읽음)
  work_order.toml        작업 지시: 로봇별 작업 순서 (상위 시스템만 읽음, 모든 시나리오 공유)
  scene.toml             초기 세계 상태 (실행기만 읽음)
  s*.toml, x*.toml       시나리오: 이름, seed, 장애, 조작자 스크립트 (실행기만 읽음), 기대 결과 [expect] (사후 검증기만 읽음).
                         s는 과제 시나리오, x는 추가 검증
  expected.sha256        모든 시나리오 출력(events, truth, audit)의 SHA-256. 다른 기기에서 같은지 확인
fleet/
  catalog/               카탈로그 읽기, 인자 바인딩, 술어의 뜻(predicates.py), 검증 (양쪽이 읽음)
  protocol.py            메시지: Command, Response, Heartbeat, Observation, JournalQuery, JournalEntry,
                         OperatorRequest, OperatorReport (조작자 스테이션 채널)
  site.py, jsonlog.py    배치 파일 읽기, 결정적 JSONL 기록
  orchestrator/          상위 시스템: 로봇 응답과 관측만으로 판단
  sim/                   가상 실행기: 실제 세계 상태, 로봇, 센서, 네트워크
  run.py                 조립 지점: 시나리오를 나눠 양쪽에 넘기고 가상 시간을 진행, 끝나면 사후 검증
  audit/                 사후 검증기: 실행이 끝난 뒤 두 로그를 읽어 판단마다 실제 상태와 대조 (어느 쪽 코드도 import하지 않음)
  repro.py               재현성: 다른 해시 시드의 자식 프로세스로 다시 실행, 기록한 해시와 비교
  console/               웹 콘솔: 로그를 같은 시간축으로 보여 주는 기록 재생 화면 (http.server + 정적 HTML/CSS/JS)
  replay/                USD 리플레이: 실행기 기록(truth.jsonl)으로 그린 장면, 실행 후 영상용 (USD 텍스트를 직접 씀)
tests/
tools/                   Isaac Sim의 Python으로 돌리는 리플레이 확인·렌더 도구 (선택, 아래 "Isaac Sim 리플레이")
docs/                    설계(architecture.md), 설계 결정(decisions.md), 단계별 메모
```

**판단 입력 제한.** `fleet.orchestrator`는 `fleet.sim`과 `fleet.audit`을 import하지 않습니다. 그래서 상위 시스템은 실행기 내부 상태나 지금 재현 중인 시나리오를 알 수 없습니다. 실행기의 내부 상태는 사후 검증기(`fleet.audit`)가 실행이 끝난 뒤 판정이 맞았는지 채점할 때만 쓰고, 사후 검증기도 양쪽 코드를 import하지 않습니다(같은 버그를 공유하지 않게). `tests/test_boundaries.py`가 세 경계를 모두 검사합니다.

## 실행 이력 읽기

`python -m fleet run`은 상위 시스템의 기록을 한 줄씩 출력합니다. 시각은 가상 시간(초)입니다.

```
t=   19.1  MF  CMD      MF-0005  MF-2#1 5/6 fasten.torque (Fastening)  tool=driver_1 screw=bracket_1.S4 ...
t=   19.3  MF  RESP     MF-0005 ACCEPTED
t=   23.3  MF  RESP     MF-0005 SUCCEEDED
t=   23.6  MF  VERDICT  V1 CONFIRMED_SUCCESS  MF-2#1 5/6 fasten.torque
                       ✓ torque_nm(bracket_1.S4) in [1.08, 1.32] [tool_controller]   bracket_1.S4.torque_nm=1.196 [MF.tool_controller 23.5]
                       ✓ bracket_1.S4 is seated   bracket_1.S4.state=seated [MF.cam_fixed 23.5]
t=   23.6  MF  ACTION   NEXT_STEP [A1]  step 6/6 place
```

실패한 단계는 작업 후 상태(`post`)와 함께 시작 조건(`pre`)의 평가도 보여 줍니다 (S2):

```
t=    6.6  RT  VERDICT  V4 CONFIRMED_FAILURE (RETRYABLE)  RT-1#1 1/3 pick.constrained  response FAILED: grasp not detected: fingers closed without contact
                       post ✗ in_hand(drink_1)   RT.holding=- [RT.cam_fixed 6.5]
                       post ✗ not at(drink_1, fridge_1.shelf_2)   drink_1.place=fridge_1.shelf_2 [RT.cam_fixed 6.5]
                       pre  ✓ at(drink_1, fridge_1.shelf_2)   drink_1.place=fridge_1.shelf_2 [RT.cam_fixed 6.5]
                       pre  ✓ hand_empty   RT.holding=- [RT.cam_fixed 6.5]
t=    6.6  RT  ACTION   RETRY [A2]  attempt 2/3 variant=alt_grasp: 결과는 없고 시작 조건이 관측으로 참 → 같은 단계를 다음 변형으로 다시 실행
t=    6.6  RT  CMD      RT-0002  RT-1#1 1/3 pick.constrained (Picking)  object=drink_1 source=fridge_1.shelf_2  attempt 2/3 variant=alt_grasp
```

예외가 생긴 틱에는 네 대의 판단을 한 번에 남깁니다 (S5, HT의 재시도도 실패한 시각, 근거는 줄임):

```
t=   35.6  --  DISPATCH HT HT-1#1 V4 CONFIRMED_FAILURE; HT TK-001 P2 이관; HT HT-1#1 미룸 → HT-3#1 먼저
                       HT 재배정 R1 HT-3#1  HT-1#1 (TK-001 P2)를 미루고 HT-3#1 먼저: 자원이 겹치지 않고 대상이 작업 전 상태라 기다려도 안전 …
                       LG 유지 K1 LG-3#1  LG-3#1 단계 3/3 stack 자율 수행
                       MF 보류 H1 MF-2#1  링크 DOWN, MF-2#1 단계 5/6 fasten.torque: MF-0005의 최종 응답을 못 받음 → 결과 모름 …
                       RT 유지 K1 RT-2#1  RT-2#1 단계 2/3 align.facing 자율 수행
                       조작자: 비어 있음, 대기열: 없음
```

| 종류 | 뜻 |
|---|---|
| `CMD` | 보낸 명령: 명령 ID, 작업 실행 ID와 단계, 스킬(Action), 인자. 재시도면 시도 번호와 변형 |
| `RESP` | 로봇의 응답: ACCEPTED(시작함), SUCCEEDED(끝났다고 봄), FAILED와 이유 |
| `VERDICT` | 판정: 규칙 ID, 판정, 관측 결과, 그리고 근거가 된 술어마다 결과(✓ 참 · ✗ 거짓 · ? 모름 · … 대기)와 쓴 관측(값, 센서, 시각) |
| `ACTION` | 후속 조치와 규칙 ID: 판정 뒤 A1~A7, 재개 A8·A9, 링크 L1·L2, 저널 J1~J3, 시야 확보 C1, 미루기 R1, 조작자 대기 H2, 조작자 뒤 확인 O2, 조작자 불가 O4 |
| `TICKET` | 조작자 티켓: 우선순위, 판정, 하면 안 되는 것, 요청 조치, 목표 상태, 재개 조건 |
| `OPERATOR` | 조작자 데스크: 배정(O1, 기다린 시간, 남은 대기열)과 조작자의 보고(STARTED, DONE, UNABLE, 메모) |
| `DISPATCH` | 로봇 `--`. 예외가 생긴 틱의 원인, 네 대의 판단(유지 K1 · 보류 H1·H2 · 재배정 R1·R2 · 완료)과 근거, 조작자 상태 |
| `HB_MISS` | 하트비트가 예정 시각까지 안 옴 (k/3). 시각은 상위 시스템이 받은 시각 기준 |
| `LINK` | 3번째 누락에 DOWN, 하트비트를 다시 받으면 UP. 첫 하트비트도 UP으로 기록 |
| `QUERY`, `JOURNAL` | 최종 응답을 못 받은 명령의 저널 조회와 로봇의 답(처리 상태, 저장된 응답) |

## 통신 단절과 재조정

시각 규칙: 링크 감시와 마감은 상위 시스템이 메시지를 **받은** 시각으로, 증거의 신선도는 로봇·센서가 메시지를 **만든** 시각끼리 비교합니다. 둘을 섞지 않습니다.

1. **링크 판정 (L1).** 하트비트는 0.5초마다 옵니다. 마지막으로 받은 시각 r에서 r + 0.6 / 1.1 / 1.6초에 누락 1~3을 기록하고, 1.6초에 DOWN입니다. 첫 하트비트 전에는 r = 시작 시각이라 시작 직후 잘못 DOWN 되지 않습니다. DOWN이면 그 로봇에 명령·조회를 보내지 않고 판정 마감을 멈춥니다.
2. **로봇 쪽.** 진행 중인 스킬을 끝까지 하고 결과를 저널에 남긴 뒤 멈춥니다. 끊긴 동안의 응답·하트비트·로봇 탑재 센서 데이터는 유실됩니다.
3. **재연결 (L2).** 최종 응답을 못 받은 명령이 있으면 저널을 조회합니다: 받지 못함(J1) → 같은 cmd_id로 재전송, 실행 중(J2) → 기다림, 끝남(J3) → 저장된 응답을 쓰고 재전송하지 않음. 저널은 처리 상태만 알려 주고, 결과(예: 체결 토크)는 재연결 뒤의 새 관측으로 판정합니다.
4. **시야 확보 (C1).** 판정에 필요한 대상이 가려져 있으면 `retract_to_view`를 한 번 보내고, 그 응답 이후의 관측만 씁니다. 그래도 가려지면 모름으로 두고 마감 뒤 단계 3 표를 따릅니다.
5. **재개 (A8·A9).** 재연결 뒤 첫 작업 명령은 이전 단계가 모두 완료이고 그 단계의 시작 조건이 새 관측으로 참일 때만 보냅니다. 아니면 조작자에게 넘깁니다. 이것은 **재개 지점 재계산**(기존 단계 순서 안에서 재개할 단계를 찾음)입니다. 관측된 상태에 맞춰 새 스킬이나 인자를 만드는 **일반 재계획**은 범위 밖이고, 그래서 대상이 바뀐 경우(CHANGED)는 이관합니다.

## 동시 운영과 조작자

로봇은 도메인마다 따로 있어 작업을 다른 로봇에게 넘기지 않습니다. 재배정은 같은 로봇의 작업 순서를 바꾸거나(R1) 수행 주체를 조작자로 바꾸는 것(R2)입니다.

| 판단 | 규칙 | 조건 |
|---|---|---|
| 유지 | K1 | 자기 작업을 자율로 계속 (재시도, 재연결 뒤 재조정, 조작자 처리 뒤 확인 포함) |
| 보류 | H1 | 링크 DOWN, 결과 불명. 명령을 보내지 않고 재연결 뒤 스스로 재조정. 원격 조작도 할 수 없으므로 조작자 대기열에 올리지 않음 |
| 보류 | H2 | 조작자 대기: P1이거나, 먼저 할 독립 작업이 없음 |
| 재배정 | R1 | P2 작업을 미루고 다음 작업을 먼저. 그 작업이 아직 아무것도 바꾸지 않았고, 다음 작업과 자원이 겹치지 않고, 미뤄 둔 작업이 없을 때만. 다음 작업 경계에서 미룬 작업을 조작자에게 넘기고 새 작업은 시작하지 않음 |
| 재배정 | R2 | 조작자가 원격 조작으로 그 단계를 수행 중. 그동안 그 로봇에는 명령을 보내지 않음 |

- **조작자 데스크 (O1).** 조작자 1명, 한 번에 티켓 하나. P1이 P2보다 먼저, 같으면 먼저 열린 순. 조작자가 비어 있고, 그 로봇의 링크가 UP이고, 로봇이 그 티켓을 기다릴 때만 배정합니다. 진행 중인 원격 조작은 빼앗지 않습니다.
- **목표 상태.** 단계 티켓(A3·A4·A6)은 그 단계의 작업 후 상태, 재개 확인 티켓(A9)은 시작 조건, 작업 티켓(A7)은 작업 성공 조건입니다. `OperatorRequest`로 보냅니다.
- **조작자 처리 뒤 (O2·O3).** 조작자의 DONE 보고도 관측으로 확인합니다. 보고 시각 이후의 관측으로 목표 상태가 참이면 O2로 재개하고, 다음 작업 명령은 재개 확인(A8)을 거칩니다. 마감까지 참이 아니면 O3로 P1 티켓을 다시 엽니다. UNABLE이면 로봇은 멈춘 채 현장 확인을 기다립니다(O4).
- **조작자는 스크립트.** 시나리오의 `[operator]`(실행기만 읽음)가 응답 시간과 작업별 원격 조작 시간·메모를 정합니다. 사람이 누르게 하면 시나리오를 반복 재현할 수 없기 때문입니다. 조작자는 모든 시나리오에 있으므로 S6·X1·X5도 작업 12개를 마칩니다.

## 판정과 후속 조치

결과는 관측이 정하고, 로봇의 응답은 결과가 관측되지 않을 때의 근거와 진단 정보로 씁니다. 응답의 이유 문자열은 분기에 쓰지 않습니다. 판정에는 그 스킬의 증거 센서가 로봇의 응답 이후에 찍은 관측만 씁니다.

**1. 관측 결과.** `post`와 `pre`를 참·거짓·모름·대기로 평가해 결과를 정합니다. 측정값은 센서 오차(`sensors.toml`의 `noise`)를 반영해, 읽은 값 ± 오차 구간이 기준에 걸치면 모름입니다.

| 결과 | post | pre | 뜻 |
|---|---|---|---|
| `DONE` | 참 | – | 작업 후 상태 확인 |
| `RETRYABLE` | 거짓 | 참 | 결과는 없고 시작 조건이 다시 성립 (대상이 작업 전 상태, 또는 체결 미달처럼 다시 해도 되는 상태) |
| `CHANGED` | 거짓 | 거짓 | 대상이 바뀐 채 남음 |
| `UNCLEAR` | 그 밖 | | 모름(가림, 측정 오차 경계) 또는 관측 없음. 마감(1.5초 + `stable` 시간)까지 기다린 뒤 판정 |

**2. 판정 (응답 × 결과).**

| 응답 \ 결과 | DONE | RETRYABLE | CHANGED | UNCLEAR |
|---|---|---|---|---|
| SUCCEEDED | V1 CONFIRMED_SUCCESS | V2 SUCCESS_NOT_OBSERVED | V2 SUCCESS_NOT_OBSERVED | V7 SUCCESS_UNVERIFIED |
| FAILED | V3 FAILURE_NOT_OBSERVED | V4 CONFIRMED_FAILURE | V5 STATE_CHANGED | V6 FAILURE_UNVERIFIED |

**3. 후속 조치 (결과 × 재실행 정책 × 남은 재시도).**

| 결과 | SAFE | VERIFY_FIRST | NEVER_BLIND |
|---|---|---|---|
| DONE | A1 진행 | A1 진행 | A1 진행 |
| RETRYABLE | A2 재시도, 소진 시 A3 이관 P2 | 같음 | 같음 |
| CHANGED | A4 이관 P1 | A4 이관 P1 | A4 이관 P1 |
| UNCLEAR | A5 재시도, 소진 시 A6 이관 P1 | A6 이관 P1 | A6 이관 P1 |

작업 판정은 T1(성공 조건 참 → 다음 작업), T2(거짓)·T3(마감까지 모름) → A7 이관 P1입니다. 이관 뒤의 처리는 위 "동시 운영과 조작자"를 따릅니다.

**재시도.** `retry.max`는 첫 시도 뒤의 자동 재시도 횟수입니다. k회차(k ≥ 2)는 `retry.variants[k−2]` 변형으로 보냅니다. 재시도는 새 실행이라 새 명령 ID를 받습니다. 같은 명령 ID는 같은 실행을 다시 전송할 때만 쓰고, 로봇은 같은 ID를 한 번만 실행합니다.

같은 내용이 `runs/<시나리오>/events.jsonl`에 JSON으로 남습니다. 실행기의 실제 상태 변화는 `truth.jsonl`에 따로 남고, 상위 시스템은 이 파일을 읽지 않습니다. 같은 시나리오를 다시 돌리면 두 파일이 바이트 단위로 같습니다.

## 웹 콘솔

`python -m fleet console --open`이 DexBench Operations Console(`http://127.0.0.1:8765/`, 이 컴퓨터에서만 접속)을 엽니다. 실행 기록은 `runs/`에서 읽으므로 먼저 `run-all`이나 콘솔의 "전체 실행"으로 만듭니다.

- **운영 탭:** 네 대의 상태 카드(링크, 네 도메인 판단 유지·보류·재배정과 근거, 현재 작업·단계·시도), 조작자 카드(처리 중인 티켓, 대기열, 티켓별 상태), 같은 시간축의 타임라인(작업·단계 막대, 판정·조치 표시, 판단 띠, 링크 띠, 조작자 레인), 이벤트 목록(CLI와 같은 문구), 이벤트 상세(선택한 이벤트의 전체 내용: 판정이면 술어별 결과와 관측값, 티켓이면 요청과 재개 조건).
- **사후 검증 탭:** 사후 검증 결과와 기대 결과, 그리고 실행기의 실제 상태(실제 링크 단절과 상위 시스템이 판단한 DOWN, 가림, 주입한 장애, 원격 조작)를 같은 시간축에. 실제 상태는 이 탭을 열 때만 따로 불러옵니다.
- **기록 재생:** 끝난 실행의 기록을 가상 시각에 맞춰 보여 줍니다. 화면에서 판단 로직, 작업 정의, 기록 해시를 바꾸지 않고, 판단을 다시 계산하지 않습니다. 버튼은 기존 명령(`run`, `run-all`, `unittest`)을 실행해 출력만 보여 주는 편의 기능이고, 해시 기록 갱신(`run-all --record`)은 명령줄에서만 합니다.
- **화면 표시:** 머리글에 지금 보는 화면을 적습니다. 운영 탭은 "운영 화면 · 상위 시스템의 관측과 판단", 사후 검증 탭은 "사후 검증 화면 · 실행기의 실제 상태 포함"이고 주황 띠가 붙습니다. 영상에서 실제 상태가 운영 화면의 관측·판단과 섞여 보이지 않게 하려는 것입니다.
- **재생:** 스페이스 재생·정지, ←/→ 0.1초(Shift 1초), 타임라인 클릭으로 이동. 주소로 시작 상태를 정합니다: `?run=s5_concurrent&t=15&speed=2&play=1&clean=1` (`clean=1`은 녹화용).
- **내보내기:** `python -m fleet console --export runs/<시나리오>`가 `runs/<시나리오>/console.html` 한 파일을 씁니다. 서버 없이 열리고 명령 버튼은 없습니다.

자세한 내용과 확인 순서는 [`docs/stage-7.md`](docs/stage-7.md)입니다.

## Isaac Sim 리플레이 (영상용)

실행이 끝난 뒤 실행기의 실제 상태(손의 이동, 물체, 실제 링크 단절, 가림, 장애, 원격 조작, 시각 t)를 USD 장면으로 그려 Isaac Sim에서 렌더합니다. 상위 시스템의 판단은 그리지 않습니다. 판단은 콘솔의 운영 화면에 있고, 영상에서는 두 화면을 나란히 둡니다.

```
python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5
#   runs/s5_concurrent/replay.usda: 데이터, 1 time code = 0.1초(틱), 실행 전체
#   runs/s5_concurrent/replay_view_18.5-23.5.usda: Isaac Sim에서 여는 파일, 30 time codes per second, 18.5~23.5초
.\tools\isaac_python.ps1 tools\usd_check.py runs\s5_concurrent\replay_view_18.5-23.5.usda    # USD를 읽어 확인 (Kit 없이)
C:\isaacsim\python.bat tools\isaac_render.py runs\s5_concurrent\replay_view_18.5-23.5.usda --mp4   # 헤드리스 렌더
C:\isaacsim\python.bat tools\frames_check.py captures\s5_concurrent_18.5-23.5 runs\s5_concurrent   # 프레임마다 t 읽기
```

- USD 생성은 표준 라이브러리이고 어느 기기에서나 됩니다. `tools/`는 Isaac Sim의 Python(USD, numpy, Pillow)으로 돌고, Isaac Sim이 `C:\isaacsim`에 있다고 가정합니다(`isaac_python.ps1`은 환경 변수 `ISAACSIM`으로 바꿀 수 있음).
- 렌더는 Movie Capture와 같은 백엔드로 카메라 `/World/Camera`, 30 fps, 패스 트레이싱 16 spp입니다. 프레임 번호 n은 t = n / 30초이고, `frames_check`가 렌더된 프레임마다 시계를 읽어 그 t와 비교합니다.
- 영상은 리플레이와 콘솔 녹화(`?run=s5_concurrent&t=18.5&speed=1&clean=1`)를 편집에서 t로 맞춥니다. 브라우저와 Isaac Sim을 실시간으로 묶지는 않습니다(D-57).

**DexBench 방 안에서 (D-59).** 같은 리플레이를 DexBench의 네 방(리테일, 물류, 제조, 호텔)을 벽 없이 2×2로 놓은 장면 안에 그립니다. 방은 Hugging Face 공개 데이터셋 `RLWRLD/DexBench-assets`에서 받아 참조만 하고(로그인 불필요, 저장소에 복사하지 않음), 로봇이 서는 자리와 앵커를 방의 설비 위에 둔 배치는 `fleet/replay/dexbench.toml`입니다. 로봇은 DexBench의 RB-Y1m 모델을 기본 자세로 세워 모양만 쓰고(관절과 물리는 끔, D-61), 손 표시가 대상까지 뻗습니다.

```
<dexbench>\.venv\Scripts\python.exe tools\dexbench_assets.py --dexbench <dexbench> e1_retail e2_logistics e3_manufacturing e4_hotel_fb --package gondola_fc --package produce_display_fc --package fridge_minifit_fc --package tote_fc --package shopping_cart_fc --package shopping_basket_fc --include "embodiments/simready/rby1m_wujihand2_beta2/**"
python -m fleet usd runs/s5_concurrent --start 18.5 --end 23.5 --dexbench <dexbench>\assets   # runs/s5_concurrent/dexbench/
C:\isaacsim\python.bat tools\isaac_render.py runs\s5_concurrent\dexbench\replay_view_18.5-23.5.usda --mp4 --out captures\dexbench_18.5-23.5
C:\isaacsim\python.bat tools\frames_check.py captures\dexbench_18.5-23.5 runs\s5_concurrent --dexbench
```

`<dexbench>`는 `git clone https://github.com/RLWRLD/DexBench`한 폴더이고, 그 안의 `.venv`에는 `huggingface_hub`만 설치합니다. 카메라는 `/World/Camera`(네 방 전체), `/World/CloseMF`, `/World/CloseHT`(클로즈업)이고, 클로즈업을 렌더할 때는 `--camera /World/CloseMF`를 붙입니다.

5초 스모크 테스트 결과, DexBench 방, GUI의 Movie Capture로 렌더하는 방법, 영상 편집 순서는 [`docs/stage-8.md`](docs/stage-8.md)입니다.

## 사후 검증과 재현성

**사후 검증.** 실행이 끝나면 사후 검증기가 상위 시스템의 주장마다 그 시각의 실제 상태(`truth.jsonl`의 INIT + 변경 기록)와 대조하고 `runs/<시나리오>/audit.json`을 씁니다. 결과는 맞음 · 정당한 모름 · 틀림이고, 통과 조건은 틀림 0입니다.

| 검사 | 상위 시스템의 주장 | 실제 상태로 확인하는 것 |
|---|---|---|
| 단계·작업 판정 | V·T 판정의 응답, 규칙, 결과 | 응답이 로봇이 보낸 것과 같은가, 규칙이 판정표와 맞는가, 결과가 그 시각 post·pre·성공 조건의 참값으로 낸 결과와 같은가 |
| 후속 조치 | 판정 다음의 A 규칙, 티켓 우선순위, 재시도 변형 | 사후 검증기가 따로 가진 조치표로 다시 계산한 것과 같은가 |
| 모름 | UNCLEAR, T3 | 그 시각 관측으로 결정할 수 없었는가: 허용 센서 없음, 판정 구간에 보이고 도착한 표본 없음(가림, 링크 단절), 기록된 측정값 ± 센서 오차 구간이 기준에 걸침(관측값이 없을 때만 참값이 기준에서 오차의 2배 이내라는 보수적 허용 범위) |
| 증거 관측값 | 근거 항목의 관측값, 참·거짓·모름, "가려짐" | 관측값이 그 시각 실제 값과 오차 안에서 같은가, 항목의 결과를 그 관측값이 뒷받침하는가, 실제로 가렸는가 |
| 재개 확인, 조작자 뒤 확인 | A8 시작 조건 참, O2 목표 상태 참 | 그 시각 참값 |
| 재실행 | 같은 단계의 두 번째 실행 | 그 실행 직전에 작업 후 상태가 거짓이었나 (참이었으면 중복 실행) |
| 링크 판정 | 하트비트 누락, DOWN, UP과 그 하트비트 | 실제 링크 단절과 하트비트 주기로 링크 규칙을 다시 돌린 결과와 시각까지 같은가 |
| 기준 시각 | 판정·재개 확인·시야 확보·조작자 확인의 since | 로봇의 최종 응답, 재연결 하트비트, 시야 확보 응답, 조작자 보고, 미룬 작업의 응답으로 다시 계산한 최소 시각 이상인가 (기록된 since를 믿지 않음) |
| 규칙 | 단절·원격 조작 중 명령 없음, 활성 티켓 하나 | 두 로그 |
| 판단 입력 | 장애 정보 없음 | `events.jsonl`에 장애 ID·장애 필드·시나리오 이름이 없음 |
| 최종 상태, 증거 신선도 | 완료한 작업, 근거 관측 | FINAL 세계의 성공 조건, 관측 시각 ≥ since |

X1·X5·X7의 모름은 정당한 모름으로 나옵니다. 실제 상태로는 완료였지만(X1 참값 1.081 N·m, X5·X7 가림), 그 시각 관측으로는 결정할 수 없었기 때문입니다(X1의 관측값 1.083 ± 0.005 구간이 기준 1.08에 걸침). 시나리오마다 의도한 흐름은 시나리오 파일의 `[expect]`(완료할 작업 수, 티켓, 나와야 할·나오면 안 되는 규칙)로 따로 확인합니다.

**사후 검증의 한계.** 사후 검증기는 상위 시스템·실행기 코드를 import하지 않고 판정표·조치표·측정 구간 규칙도 따로 가지지만, 술어의 뜻·인자 바인딩·조건 문구는 세 쪽이 공유합니다. 그 안의 오류는 모든 쪽에서 똑같이 생겨 사후 검증을 통과하므로, 손으로 쓴 기준 사례(`tests/test_reference_cases.py`)로 따로 확인합니다.

**재현성.** 같은 시나리오는 프로세스와 기기가 달라도 세 파일(events, truth, audit)이 바이트 단위로 같아야 합니다. `run-all`이 모든 시나리오를 문자열 해시 시드가 다른 자식 프로세스에서 한 번 더 돌려 비교하고(rerun: 자식이 종료 코드 0으로 끝나고 해시가 같아야 same), 기록한 해시 `scenarios/expected.sha256`와도 비교합니다(record). 기록은 기준값이고, 다른 기기에서 같은지는 그 기기에서 돌려야 확인됩니다(확인한 기기: [`docs/stage-6.md`](docs/stage-6.md) "기기별 확인"). 다른 기기에서는 clone 뒤 `python -m fleet run-all`의 record 열이 모두 same인지 보면 됩니다. 맥에서는 `shasum -a 256 -c scenarios/expected.sha256`로도 확인할 수 있습니다. 로그가 바뀌는 의도한 변경 뒤에는 `python -m fleet run-all --record`로 기록을 갱신합니다.

## 작업 정의

작업 하나가 파일 하나(`catalog/tasks/<domain>/<ID>.toml`)입니다.

| 필드 | 뜻 |
|---|---|
| `id`, `domain`, `name` | 작업 ID, 도메인, 이름. World 작업의 이름은 DexBench World 이름과 같아야 함 |
| `world` | 그 도메인의 DexBench World 작업이면 `true` |
| `instruction` | 지시문. `{param}` 자리는 `params` 값으로 채움 |
| `priority` | 1(가장 급함)~3 |
| `resources` | 작업이 점유하는 설비·구역. 작업 순서를 바꿀 때 충돌 확인에 씀 |
| `params` | 작업 인자의 기본값 |
| `[[steps]]` | 스킬 순서. 단계마다 `skill`과 `args`. `foreach`로 같은 스킬을 대상마다 반복 |
| `[success].all` | 작업 성공 조건. 상태 술어 목록이고 모두 참이어야 성공 |

예 (`catalog/tasks/manufacturing/MF-2.toml`의 일부):

```toml
[[steps]]
skill = "pick"
args = { object = "{tool}", source = "{tool_stand}" }

[[steps]]
skill = "fasten.torque"
foreach = { screw = "{screws}" }      # 나사 4개 → 단계 4개로 펼침
args = { tool = "{tool}", screw = "{screw}", torque_nm = "{torque_nm}", torque_min = "{torque_min}", torque_max = "{torque_max}" }

[success]
all = [
  { pred = "measure_in_range", quantity = "torque_nm", target = "{screw}", min = "{torque_min}", max = "{torque_max}", source = "tool_controller", foreach = { screw = "{screws}" } },
  { pred = "state_is", target = "{screw}", state = "seated", foreach = { screw = "{screws}" } },
]
```

스킬의 Action은 작업 파일이 아니라 스킬 등록부(`catalog/skills.toml`)에 적습니다. 그래서 작업의 모든 단계에 Action이 붙고, 같은 스킬을 쓰는 작업은 같은 판정 규칙을 공유합니다.

### 상태 술어

DexBench는 Skill을 방법이 아니라 초기 상태와 최종 상태로 정의합니다. 같은 방식으로 스킬마다 `pre`(작업 전 상태)와 `post`(작업 후 상태)를, 작업마다 `success`를 상태 술어로 적습니다. 상위 시스템은 이 술어를 관측으로 평가합니다. `post`가 참이면 완료, `pre`가 그대로 참이면 대상이 바뀌지 않은 실패, 둘 다 관측할 수 없으면 완료 여부 불명입니다.

| 술어 | 필드 | 뜻 |
|---|---|---|
| `at` | `object`, `place` | 물체가 그 위치에 있음 |
| `in_hand` | `object` | 로봇 손에 있음 |
| `hand_empty` | | 손이 비어 있음 |
| `pose_within` | `object`, `target`, `tol_mm`, `tol_deg` | 목표 자세와의 오차가 허용 범위 안 |
| `stable` | `object`, `seconds` | 놓은 뒤 그 시간 동안 움직이지 않음 |
| `measure_in_range` | `quantity`, `target`, `min`·`max`, `source` | 측정값이 범위 안 (토크, 커버리지, 개수 등) |
| `state_is` | `target`, `state` | 관측된 상태 값 (예: `seated`, `adhered`, `barcode_up`) |

모든 술어에 `negate = true`를 붙일 수 있습니다.

### 재실행 정책

스킬마다 다시 실행해도 되는 조건을 정해 둡니다. 결과를 모를 때 이미 끝난 동작을 중복 실행하지 않기 위한 장치입니다. 위 "후속 조치" 표가 이 정책을 씁니다.

| 정책 | 뜻 | 스킬 |
|---|---|---|
| `SAFE` | 이미 효과가 났어도 다시 하면 무해. 결과를 확인할 수 없을 때도 재시도(A5) | `transport`, `align.facing`, `reorient.inhand`, `wipe` |
| `VERIFY_FIRST` | `post` 거짓과 `pre` 참이 관측됐을 때만 재시도(A2). 확인할 수 없으면 이관(A6). 대상이 바뀌면 재개 지점이 없어 이관(A4) | `pick.*`, `place`, `stack`, `insert.precision`, `fasten.torque`, `reshape.fold` |
| `NEVER_BLIND` | 되돌릴 수 없음. `pre`가 그대로임이 관측됐을 때만 재시도(A2)하고, 그 밖에는 조작자에게 넘김(A4·A6). 재계획도 하지 않음 | `affix.label`, `bind.tie` |

## 새 작업 추가

작업은 파일로 더하고 코드는 바꾸지 않습니다. 등록부에 없는 스킬이 필요할 때만 `catalog/skills.toml`에 스킬(Action, pre·post, 증거 센서, 재실행 정책)을 추가하고 실행기에 구현합니다. 어느 경우에도 상위 시스템 코드는 그대로입니다.

1. **작업 정의:** `catalog/tasks/<domain>/<ID>.toml`을 씁니다(형식은 위 "작업 정의"). 같은 도메인의 작업 파일을 복사해 고치는 것이 가장 빠릅니다.
2. **검사:** `python -m fleet validate`. 없는 스킬, 빠진 인자, 정의되지 않은 `{param}`, 같은 도메인 안의 중복 Action 구성, 도메인당 작업 수와 전체 Action 수를 검사합니다.
3. **작업 지시:** 그 도메인 로봇의 큐(`[queues]`)에 작업 ID를 넣습니다. 상위 시스템이 받는 입력은 카탈로그, 배치, 작업 지시뿐입니다.
4. **장면:** 가상 실행기에서 돌리려면 작업이 쓰는 물체와 초기 상태를 장면 파일의 그 로봇 셀에 넣습니다. 실제 로봇이나 시뮬레이터에서는 현장이 이 역할을 합니다.
5. **실행:** 작업 지시와 장면을 `[inputs]`로 가리키는 시나리오 파일을 만들고 `python -m fleet run scenarios/<파일>.toml`로 돌립니다. 판정, 후속 조치, 사후 검증은 기존 작업과 같은 규칙을 씁니다.

예: 바구니의 음료를 냉장고 선반에 다시 놓는 RT-4(`pick` → `place`, 둘 다 등록부에 있음). 작업 파일 전체는 `tests/test_new_task.py`에 있고, 이 테스트가 카탈로그 사본에서 위 순서를 그대로 실행해 단계 판정 V1 두 번, 작업 판정 T1, 사후 검증 통과를 확인합니다.

```toml
# scenarios/work_order_rt4.toml
[queues]
RT = ["RT-4"]

# scenarios/scene_rt4.toml
[cells.RT]
"drink_2" = { place = "basket_2", state = "intact" }

# scenarios/n1_rt4.toml (s·x로 시작하지 않으므로 run-all과 기록 해시에 들어가지 않음)
name = "n1_rt4"
seed = 1
[inputs]
work_order = "work_order_rt4.toml"
scene = "scene_rt4.toml"
```

기록된 15개 시나리오는 모두 `scenarios/work_order.toml`과 `scene.toml`을 함께 씁니다. 새 작업을 그 두 파일에 넣어 정식으로 운영하면 모든 시나리오의 로그가 바뀌므로, 시나리오마다 기대 결과(`[expect]`의 `tasks_done`)를 고치고 `python -m fleet run-all --record`로 기록 해시를 다시 씁니다. Isaac Sim 리플레이에도 그리려면 새 위치(예: `basket_2`, `fridge_1.shelf_1`)를 `fleet/replay/layout.toml`(DexBench 방은 `fleet/replay/dexbench.toml`)의 그 셀 앵커에 더합니다.

## 현재 카탈로그

`python -m fleet validate --markdown`의 출력입니다.

| 도메인 | ID | 작업 | 스킬 순서 (Action) | 성공 조건 |
|---|---|---|---|---|
| retail | RT-1 | **Drink from a fridge shelf** (World) | pick.constrained (Picking) → transport (Transporting) → place (Placing) | at(drink_1, basket_1)<br>not at(drink_1, fridge_1.shelf_2)<br>hand_empty |
| retail | RT-2 | Face products to the shelf edge | align.facing (Aligning) ×3 | front_offset_mm({row}) ≤ 5 [cam_fixed], row ∈ {shelf_A.row_1, shelf_A.row_2, shelf_A.row_3} |
| retail | RT-3 | Affix a price label | pick.thin (Picking) → affix.label (Affixing) | at(label_17, shelf_B.product_3)<br>label_17 is adhered<br>hand_empty |
| logistics | LG-1 | **Box from cage to conveyor** (World) | pick.constrained (Picking) → transport (Transporting) → place (Placing) | at(box_31, conveyor_1.infeed)<br>not at(box_31, cage_1.slot_3)<br>hand_empty |
| logistics | LG-2 | Turn a box barcode-up without releasing it | pick (Picking) → reorient.inhand (Reorienting) → place (Placing) | at(box_32, scan_station_1)<br>box_32 is barcode_up<br>hand_empty |
| logistics | LG-3 | Stack a box on a pallet | pick (Picking) → transport (Transporting) → stack (Stacking) | pose(box_33) within 10 mm / 3° of pallet_1.L1.S2<br>stable(box_33, 2 s)<br>hand_empty |
| manufacturing | MF-1 | **Drawer into a washer** (World) | pick (Picking) → transport (Transporting) → insert.precision (Precision Insertion) | insertion_depth_mm(drawer_1) ≥ 300 [proprio]<br>protrusion_mm(drawer_1) ≤ 1 [cam_fixed]<br>hand_empty |
| manufacturing | MF-2 | Tighten screws to a specified torque | pick (Picking) → fasten.torque (Fastening) ×4 → place (Placing) | torque_nm({screw}) in [1.08, 1.32] [tool_controller], screw ∈ {bracket_1.S1, bracket_1.S2, bracket_1.S3, bracket_1.S4}<br>{screw} is seated, screw ∈ {bracket_1.S1, bracket_1.S2, bracket_1.S3, bracket_1.S4}<br>hand_empty |
| manufacturing | MF-3 | Bind a wire harness with a cable tie | pick (Picking) → bind.tie (Binding) | harness_1.B2 is bound<br>bundle_diameter_mm(harness_1.B2) ≤ 18 [cam_wrist]<br>hand_empty |
| hotel | HT-1 | **Plate stack to a cart** (World) | pick.bimanual (Picking) → transport (Transporting) → place (Placing) | at(plate_stack_1, cart_1.top)<br>plate_count(plate_stack_1) = 6 [cam_fixed]<br>hand_empty |
| hotel | HT-2 | Fold a towel | pick.deformable (Picking) → reshape.fold (Reshaping) → place (Placing) | at(towel_3, linen_shelf_1)<br>towel_3 is folded_half_twice<br>hand_empty |
| hotel | HT-3 | Wipe a table | pick (Picking) → wipe (Wiping) → place (Placing) | coverage_pct(table_4) ≥ 95 [cam_fixed]<br>residue_spots(table_4) ≤ 0 [cam_fixed]<br>hand_empty |

Action 12개: Picking, Reorienting, Transporting, Placing, Stacking, Aligning, Precision Insertion, Fastening, Binding, Reshaping, Wiping, Affixing

World 작업의 스킬 분해는 DexBench World 페이지를 보고 맞출 예정입니다. 제조 World(Drawer into a washer)는 서랍을 레일 끝까지 미는 동작을 Actuation으로 보는 해석도 후보입니다.
