# DexBench Orchestrator

휴머노이드 네 대가 DexBench의 네 도메인(리테일, 물류, 제조, 호텔)에서 동시에 일하도록 운영하는 상위 시스템입니다. 로봇마다 작업이 끝났는지 실행 응답과 관측만으로 판정하고, 통신이 끊기거나 관측이 막혔을 때 보류·재시도·재계획·원격 조작자 이관·재개 중 무엇을 할지 결정합니다.

> **진행 상황:** 2단계. 4대가 작업 12개를 동시에 수행하는 정상 완료 시나리오(S1)가 끝까지 돕니다. 실패·통신 단절·동시 발생 시나리오는 3~5단계에서 추가합니다.
> 설계: [`docs/architecture.md`](docs/architecture.md) · 설계 결정과 이유: [`docs/decisions.md`](docs/decisions.md)

## 실행

Python 3.11 이상이면 되고 외부 패키지는 쓰지 않습니다(`tests/test_dependencies.py`가 확인). 저장소 루트에서 실행합니다.

```
python -m fleet run scenarios/s1_normal.toml   # 시나리오 실행: 실행 이력을 출력하고 runs/s1_normal/에 로그 저장
python -m fleet run scenarios/s1_normal.toml --quiet   # 요약만
python -m fleet validate              # 작업 카탈로그를 과제 조건으로 검사하고 작업 목록 출력
python -m fleet validate --markdown   # 같은 목록을 Markdown 표로 (아래 "현재 카탈로그")
python -m unittest -v                 # 테스트
```

가상환경을 쓰려면 저장소 루트에서 `python -m venv .venv`로 만들고, 그 안의 Python으로 위 명령을 실행합니다. 설치할 패키지는 없습니다.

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
  s1_normal.toml         시나리오: 이름, seed, 장애 (실행기만 읽음)
fleet/
  catalog/               카탈로그 읽기, 인자 바인딩, 술어의 뜻(predicates.py), 검증 (양쪽이 읽음)
  protocol.py            메시지: Command, Response, Heartbeat, Observation
  site.py, jsonlog.py    배치 파일 읽기, 결정적 JSONL 기록
  orchestrator/          상위 시스템: 로봇 응답과 관측만으로 판단
  sim/                   가상 실행기: 숨은 세계 상태, 로봇, 센서, 네트워크
  run.py                 조립 지점: 시나리오를 나눠 양쪽에 넘기고 가상 시간을 진행
  audit/                 (단계 6) 실행이 끝난 뒤 판정을 숨은 상태와 대조
tests/
docs/                    설계(architecture.md), 설계 결정(decisions.md), 단계별 메모
```

**판단 입력 제한.** `fleet.orchestrator`는 `fleet.sim`과 `fleet.audit`을 import하지 않습니다. 그래서 상위 시스템은 실행기 내부 상태나 지금 재현 중인 시나리오를 알 수 없습니다. `tests/test_boundaries.py`가 이를 검사합니다. 실행기의 내부 상태는 감사기(`fleet.audit`)가 판정이 맞았는지 채점할 때만 씁니다.

## 실행 이력 읽기

`python -m fleet run`은 상위 시스템의 기록을 한 줄씩 출력합니다. 시각은 가상 시간(초)입니다.

```
t=   19.1  MF  CMD      MF-0005  MF-2#1 5/6 fasten.torque (Fastening)  tool=driver_1 screw=bracket_1.S4 ...
t=   19.3  MF  RESP     MF-0005 ACCEPTED
t=   23.3  MF  RESP     MF-0005 SUCCEEDED
t=   23.6  MF  VERDICT  V1 CONFIRMED_SUCCESS  MF-2#1 5/6 fasten.torque
                       ✓ torque_nm(bracket_1.S4) in [1.08, 1.32] [tool_controller]   bracket_1.S4.torque_nm=1.205 [MF.tool_controller 23.5]
                       ✓ bracket_1.S4 is seated   bracket_1.S4.state=seated [MF.cam_fixed 23.5]
t=   23.6  MF  ACTION   NEXT_STEP  step 6/6 place
```

| 종류 | 뜻 |
|---|---|
| `CMD` | 보낸 명령: 명령 ID, 작업 실행 ID와 단계, 스킬(Action), 인자 |
| `RESP` | 로봇의 응답: ACCEPTED(시작함), SUCCEEDED(끝났다고 봄), FAILED |
| `VERDICT` | 판정: 규칙 ID, 판정, 그리고 근거가 된 술어마다 결과(✓ 참 · ✗ 거짓 · ? 모름 · … 대기)와 쓴 관측(값, 센서, 시각) |
| `ACTION` | 판정에 따른 후속 조치 |

같은 내용이 `runs/<시나리오>/events.jsonl`에 JSON으로 남습니다. 실행기의 숨은 상태 변화는 `truth.jsonl`에 따로 남고, 상위 시스템은 이 파일을 읽지 않습니다. 같은 시나리오를 다시 돌리면 두 파일이 바이트 단위로 같습니다.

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

스킬마다 다시 실행해도 되는 조건을 정해 둡니다. 통신이 끊겨 결과를 모를 때 이미 끝난 동작을 중복 실행하지 않기 위한 장치입니다.

| 정책 | 뜻 | 스킬 |
|---|---|---|
| `SAFE` | 이미 효과가 났어도 다시 하면 무해 | `transport`, `align.facing`, `reorient.inhand`, `wipe` |
| `VERIFY_FIRST` | 관측으로 `post`가 거짓임을 확인한 뒤에만 다시 실행 | `pick.*`, `place`, `stack`, `insert.precision`, `fasten.torque`, `reshape.fold` |
| `NEVER_BLIND` | 되돌릴 수 없음. `pre`가 그대로임을 확인했을 때만 자동 재시도하고, 그 밖에는 조작자에게 넘김 | `affix.label`, `bind.tie` |

## 새 작업 추가

1. `catalog/tasks/<domain>/<ID>.toml`을 씁니다. 같은 도메인의 작업 파일을 복사해 고치는 것이 가장 빠릅니다.
2. `python -m fleet validate`로 확인합니다. 없는 스킬, 빠진 인자, 정의되지 않은 `{param}`, 같은 도메인 안의 중복 Action 구성, 도메인당 작업 수와 전체 Action 수를 검사합니다.
3. 등록부에 없는 스킬이 필요할 때만 `catalog/skills.toml`에 스킬을 추가하고 실행기에 구현합니다. 상위 시스템 코드는 바꾸지 않습니다.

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
