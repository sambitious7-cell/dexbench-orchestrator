# 단계 2 설계 메모: 최소 실행 → S1

목표: 4대가 작업 12개를 장애 없이 끝내고, `events.jsonl`(상위 시스템)과 `truth.jsonl`(실행기)이 생기고, 두 번 실행한 로그가 바이트 단위로 같음.

## 만들 것

| 파일 | 내용 |
|---|---|
| `catalog/sensors.toml` | 센서 종류별 보고 필드, 경로(셀망·로봇 링크), 주기, 노이즈. 양쪽이 공유하는 센서 사양 |
| `fleet/catalog/predicates.py` | 술어가 읽는 필드와 참이 되는 조건. 실행기(숨은 상태)와 상위 시스템(관측)이 같은 정의를 씀 |
| `fleet/protocol.py` | 메시지: Command, Response, Heartbeat, Observation |
| `fleet/jsonlog.py` | JSONL 기록 (실수 4자리 반올림, UTF-8, LF) |
| `fleet/sim/` | world, effects(post 술어를 세계에 적용), robot(접근·작업·후퇴, 명령 저널), sensors, network, executor |
| `fleet/orchestrator/` | work_order, planner, belief(관측 상태), evaluate(참·거짓·모름·대기), verifier(V1만), robot_loop, orchestrator, log |
| `fleet/run.py` | 조립 지점. 시나리오를 나눠 양쪽에 넘기고 0.1초 틱을 진행 |
| `scenarios/` | `site.toml`(배치, 양쪽), `work_order.toml`(상위 시스템), `scene.toml`(실행기), `s1_normal.toml`(seed, 장애 없음) |

## 정하는 것 (추천안으로 진행, 바꾸려면 말해 주세요)

1. **입력 파일 분리.** 상위 시스템은 카탈로그 + `site.toml` + `work_order.toml`만 받습니다. 실행기는 카탈로그 + `site.toml` + `scene.toml` + 시나리오(seed, 장애)를 받습니다. 모든 시나리오가 같은 작업 지시를 씁니다.
2. **센서 경로.** 고정 카메라·오버헤드 카메라·바코드 스캐너는 셀망(로봇 링크가 끊겨도 보고), 손목 카메라·공구 컨트롤러·고유수용은 로봇 링크로 전달. 단절 중 체결 토크를 알 수 없는 이유가 됨(단계 4).
3. **판정 증거.** 단계 판정에는 스킬의 `evidence` 센서만 쓰고, 응답을 보낸 시각 이후에 찍힌 관측만 인정. 마감(1.5초 + `stable` 시간)까지 결론이 안 나면 단계 2에서는 HOLD(단계 3에서 V2~V8로 대체).
4. **스킬 효과(D-10).** 실행기는 작업 단계(접근 30% · 작업 40% · 후퇴 30%) 중 작업이 끝날 때 post 술어를 세계에 적용. 측정값은 범위 가운데, 한쪽 범위면 경계 안쪽 값. 수락 전에 pre 술어를 숨은 상태로 확인해 거짓이면 FAILED.
5. **명령 저널.** 로봇은 `cmd_id`별 결과를 남기고 같은 ID가 다시 오면 저장된 응답만 다시 보냄(단계 4의 중복 방지 기반).
6. **카탈로그 수정.** MF-2는 드라이버를, HT-3는 행주를 마지막에 제자리에 둠(다음 작업의 집기 pre `hand_empty` 때문). `insert.precision`·`bind.tie` post에 `at` 추가(놓은 물체의 위치). `ft_sensor`는 모델이 없어 증거 목록에서 빼고 `insert.precision`은 `proprio` 사용. 검증기가 "증거 센서가 술어 필드를 보고할 수 있는가"도 확인.
7. **작업 순서(모든 시나리오 공유).** RT: RT-1, RT-3, RT-2 · LG: LG-1, LG-3, LG-2 · MF: MF-2, MF-1, MF-3 · HT: HT-2, HT-1, HT-3. 장애를 넣을 단계(RT-1, RT-3, LG-3, MF-2의 S4, HT-1)가 네 대 모두 일하는 시간대에 오도록 고름.
8. **결정성.** 정수 틱, 로봇·센서 ID 순서 처리, 센서마다 `random.Random(f"{seed}:{sensor_id}")`의 정수 노이즈, 실수 4자리 반올림.

## 로그 한 줄의 모양 (예정)

```
t=   6.6  RT  VERDICT  V1 CONFIRMED_SUCCESS  RT-1#1 step 1/3 pick.constrained
              ✓ in_hand(drink_1)                 RT.holding = drink_1        [RT.cam_fixed 6.5]
              ✓ not at(drink_1, fridge_1.shelf_2)  drink_1.place = RT.hand   [RT.cam_fixed 6.5]
t=   6.6  RT  CMD      RT-0002  RT-1#1 step 2/3 transport  object=drink_1 destination=basket_1.approach
```

## 진행 순서

1. 카탈로그 수정 + `sensors.toml` + `predicates.py` + 검증기 확장 → 테스트 ✅
2. `protocol.py`, `jsonlog.py` ✅
3. 실행기 → 단위 테스트 ✅
4. 상위 시스템 → 단위 테스트 ✅
5. `run.py`, CLI, 시나리오 파일 → S1 실행, 결정성 테스트 ✅
6. `decisions.md`, `architecture.md` 갱신 → 커밋 ✅

## 결과

- `python -m fleet run scenarios/s1_normal.toml`: 작업 12개 완료, 가상 시간 61.6초. 단계 판정 37개 모두 V1, 작업 판정 12개 모두 T1, FAILED 응답 0건
- 로그: `events.jsonl` 229줄, `truth.jsonl` 187줄. 두 번 실행한 SHA-256이 같음
- 네 대가 함께 일한 구간: 0~51.6초. MF-2의 마지막 체결 명령은 19.1초, LG-3은 37.1초에 끝남
- 테스트 71개 통과. 결정 기록은 `decisions.md` D-10~D-13, D-15~D-19

## 읽을 순서

1. `fleet/run.py`: 시나리오를 나누고 틱을 돌리는 곳. 전체 흐름이 한눈에 보임
2. `fleet/orchestrator/robot_loop.py`: 단계 상태 기계와 판정 요청
3. `fleet/orchestrator/evaluate.py` + `belief.py`: 관측만으로 술어를 참·거짓·모름·대기로 평가
4. `fleet/sim/robot.py` + `effects.py`: 실행기 쪽. 접근·작업·후퇴, pre 확인, post 적용, 명령 저널
