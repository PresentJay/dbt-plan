# dbt-plan

`dbt run` 전에 위험한 DDL 변경을 경고하는 정적 분석 도구.

dbt 버전의 `terraform plan`입니다. dbt가 컴파일한 SQL을 비교해 위험을 알려줍니다.

## 어떻게 보이는가

```text
$ dbt-plan check

dbt-plan -- 4 model(s) changed
  dialect: snowflake (default; adapter: unknown)
  baseline: unknown revision, unknown snapshot time


Review required: DESTRUCTIVE (before policy; exit policy is separate)
Next: Review the finding evidence and affected source files before running dbt.
Next: Resolve the unreadable downstream SQL and recompile before rerunning check.

DESTRUCTIVE  int_order_enriched (incremental, sync_all_columns)
  ADD COLUMN  billing_method
  ADD COLUMN  shipping_city
  DROP COLUMN  billing_info
  DROP COLUMN  shipping_info
  Downstream: dim_customers, fct_daily_sales (2 model(s))
  >> BROKEN_REF  fct_daily_sales: reads dropped column(s): shipping_info

SAFE  dim_customers (table)
  CREATE OR REPLACE TABLE

SAFE  dim_publishers (table)
  CREATE OR REPLACE TABLE

SAFE  fct_daily_sales (incremental, append_new_columns)
  ADD COLUMN  total_sales

Causal explanations (before policy)

- DESTRUCTIVE cascade.broken_ref: source model.sample.int_order_enriched; affected model.sample.fct_daily_sales
  reads dropped column(s): shipping_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: (not recorded); evidence: legacy_cascade / unknown / provenance_unavailable; raw risk: broken_ref; waiver eligible: false
  Review: provenance_unavailable
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None
  Step: model.sample.int_order_enriched -> model.sample.fct_daily_sales; exact direct compiled read; root attribution not established; removed shipping_info
    Config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.drop_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  DROP COLUMN; column: billing_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.add_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  ADD COLUMN; column: billing_method
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.add_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  ADD COLUMN; column: shipping_city
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.drop_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  DROP COLUMN; column: shipping_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- WARNING input.refusal: source model.sample.dim_customers; affected model.sample.dim_customers
  Unresolved compiled SQL read from int_order_enriched while checking int_order_enriched; affected columns: billing_info, shipping_info
  Source change: not recorded
  Affected/evidence columns: (not recorded); evidence: input / unknown / read_unresolved; raw risk: warning; waiver eligible: false
  Review: read_unresolved
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.replace_table: source model.sample.dim_customers; affected model.sample.dim_customers
  CREATE OR REPLACE TABLE
  Source change: not recorded
  Affected/evidence columns: country, created_at, customer_id, customer_tier; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/dim_customers.sql
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.replace_table: source model.sample.dim_publishers; affected model.sample.dim_publishers
  CREATE OR REPLACE TABLE
  Source change: not recorded
  Affected/evidence columns: end_date, publisher_id, publisher_name, start_date; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/dim_publishers.sql
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.add_column: source model.sample.fct_daily_sales; affected model.sample.fct_daily_sales
  ADD COLUMN; column: total_sales
  Source change: added total_sales; removed (not recorded)
  Affected/evidence columns: order_count, order_date, shipping_info, store_id, total_sales, unique_customers; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/fct_daily_sales.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

  Observation: model.sample.int_order_enriched -> model.sample.dim_customers; unknown read check; not a column-flow edge; columns (not recorded); read_unresolved
Explanation detail omitted: 0 associations; 0 graph edges not displayed. Full relevant graph and findings: JSON.
External consumer coverage: unknown. Exposures are declared consumers only.

dbt-plan: 4 checked, 3 safe, 0 warning, 1 destructive, 1 cascade risk(s); overall review: DESTRUCTIVE (before policy)
```

## 무엇을 하는가

PR에서 dbt 모델이 변경되었을 때, 컴파일된 SQL 비교로:

- **컬럼 변경 감지**: ADD/DROP COLUMN
- **위험도 판정**: materialization × on_schema_change 규칙 기반
- **하위 모델 영향 분석**: 삭제된 컬럼을 참조하는 downstream 모델 감지
- **타입 변경 감지**: 명시적 `CAST`의 타입을 비교하고, 한쪽에만 CAST가 생기거나 사라져도 검토 요청
- **설정 변경 감지**: materialization/on_schema_change 정책과 database/schema/alias 이동

실행하지 않습니다. Warehouse에 접속하지 않습니다. 파일을 읽고, 비교하고, 경고합니다.

## 빠른 시작

샘플에 포함된 컴파일 파일로 dbt 설치 없이 결과를 볼 수 있습니다.
[샘플 실행 방법](examples/sample-project/README.md)

Git으로 관리하는 dbt 프로젝트 디렉터리에서 평소 `dbt compile`에 쓰는 환경으로 실행하세요.

```bash
python -m pip install dbt-plan
dbt-plan run
```

`run`은 커밋하지 않은 변경을 `HEAD`와 비교합니다. 브랜치에 커밋한 변경까지
검사하려면 `dbt-plan run --against main`으로 `main`과 갈라진 커밋을 기준으로 삼으세요.
두 명령은 현재 쓰는 `dbt compile`의 연결 설정과 자격 증명을 사용합니다.

직접 비교하려면 기준 리비전에서 `dbt compile && dbt-plan snapshot`을 실행하세요.
모델이나 매크로를 수정한 뒤에는 `dbt compile && dbt-plan check`로 비교합니다.
`check`는 저장한 기준선과 현재 컴파일 파일을 읽습니다.

### 더 많은 명령

```bash
dbt-plan init              # .dbt-plan.yml 설정 파일 생성
dbt-plan stats             # 프로젝트 분석
dbt-plan ci-setup          # GitHub Actions 워크플로우 생성
dbt-plan agent-setup       # AGENTS.md 생성 — 코딩 에이전트에게 체크 실행법을 알려줌
dbt-plan check --format github   # GitHub 마크다운 출력
dbt-plan check --format json     # CI 파이프라인용 JSON
dbt-plan check --select model1   # 특정 모델만 체크
```



## 범위

| 범위 안 | 범위 밖 |
|---------|---------|
| 컬럼 ADD/DROP 감지 | `dbt run` 시뮬레이션 |
| materialization × osc 위험도 규칙 | Warehouse 접속 |
| Cascade broken ref / build failure | `seed` / `source` 변경 감지 |
| 설정 변경 감지 | `pre_hook` / `post_hook` DDL |
| CI exit codes + 구조화 출력 | `full_refresh` 모드 판정 |

**설계 원칙**: 거짓 경고는 괜찮고, 거짓 안전은 절대 안 됩니다.

## DDL 예측 규칙

| materialization | on_schema_change | 예측 DDL | 판정 |
|-----------------|------------------|----------|------|
| table | 무관 | `CREATE OR REPLACE TABLE` | SAFE |
| view | 무관 | `CREATE OR REPLACE VIEW` | SAFE |
| ephemeral | 무관 | (물리 오브젝트 없음) | SAFE |
| snapshot | 무관 | REVIEW REQUIRED | WARNING |
| incremental | ignore | 스키마 DDL 없음; 기존 테이블의 컬럼 변경은 빌드 실패 가능 | 컬럼 변경·분석 불가 시 WARNING |
| incremental | fail | 빌드 실패 | WARNING |
| incremental | append_new_columns | `ADD COLUMN`만 | SAFE |
| incremental | sync_all_columns | `ADD + DROP COLUMN` | 컬럼 삭제 시 DESTRUCTIVE |
| 전체 | (모델 삭제) | MODEL REMOVED | DESTRUCTIVE |
| 전체 | (알 수 없는 osc) | `UNKNOWN on_schema_change` | WARNING |
| materialized_view / 커스텀 | (미설정) | `UNKNOWN materialization` | WARNING |
| materialized_view / 커스텀 | (osc 설정됨) | incremental 규칙을 따름 | osc에 따름 |

## 지원 환경

- Python 3.10 이상이 필요합니다. CI는 Linux와 Windows에서 Python 3.10~3.14를 검사합니다.
- 분석에는 `sqlglot>=28.0.0`이 필요합니다. 선택 설치 옵션 `dbt`는 dbt Core와
  dbt-duckdb를 각각 1.7.0 이상으로 설치합니다. 통합 CI는 Ubuntu에서 Core 1.11.7과
  dbt-duckdb 1.10.1을 사용합니다.
- Fusion `2.0.0-preview.218`로 Snowflake 예제 모델 세 개를 컴파일한 기록이 있습니다.
  [검증 결과](docs/use-cases.md#2-a-pull-request-from-a-fork-on-fusion)
- Snowflake, BigQuery, Redshift, Postgres, DuckDB 등의 SQL 방언은 매니페스트에서
  선택합니다. 방언별 범위는 [분석 한계](docs/analysis-limits.md)를 참고하세요.
- CTE, UNION ALL, QUALIFY, 윈도우 함수, VARIANT 접근

## 기여하기

개발 환경과 기여 절차는 [CONTRIBUTING.md](CONTRIBUTING.md)를 참고하세요.

**기여자 CI 안내:** 이 저장소에 PR을 열면 봇이 하나의 상태 댓글을 갱신해
검사 대상 커밋, 실행 승인 대기 여부, 실패한 작업 링크를 알려줍니다.
`/ci` 댓글로 상태를 새로고침하고, 일시적인 실행 오류는 `/ci retry`로 재시도할 수 있습니다.
외부 기여의 실행 승인은 여전히 관리자가 처리하며, 재시도로 우회할 수 없습니다.
[명령과 제한 사항](CONTRIBUTING.md#checking-ci-on-your-pull-request)을 확인하세요.
이 기능은 dbt-plan 자체에 기여하는 PR용이며, 사용자 dbt 프로젝트에 설치하는 Action과는 별개입니다.

## 라이선스

Apache-2.0
