import pytest
from datarescue.warehouse.sqlpolicy import check, SqlPolicyError

T = {"raw_payments", "stg_payments", "snap.stg_payments", "fx_rates"}


def rule(sql, profile="investigate"):
    with pytest.raises(SqlPolicyError) as e:
        check(sql, allowed_tables=T, profile=profile)
    return e.value.rule


def test_plain_select_allowed_and_limited():
    c = check("select api_version, count(*) from raw_payments group by 1", allowed_tables=T, profile="investigate", row_limit=50)
    assert c.sql.endswith("LIMIT 50") and c.tables == {"raw_payments"}


def test_ctes_and_snapshot_allowed():
    c = check("with x as (select * from stg_payments) select count(*) from x join snap.stg_payments s using (payment_id)", allowed_tables=T, profile="transform")
    assert c.tables == {"stg_payments", "snap.stg_payments"}


@pytest.mark.parametrize("sql,expected", [
    ("drop table raw_payments", "not_select"),
    ("delete from raw_payments", "not_select"),
    ("select 1; drop table raw_payments", "multiple_statements"),
    ("select * from read_csv('/etc/passwd')", "forbidden_function"),
    ("select * from '/etc/passwd'", "table_function"),
    ("select getenv('HOME')", "forbidden_function"),
    ("select * from secrets_table", "unknown_table"),
    ("attach 'x.db' as y", "not_select"),
    ("copy raw_payments to 'out.csv'", "not_select"),
    ("select * from duckdb_settings()", "forbidden_function"),
    ("create table x as select 1", "not_select"),
    ("pragma database_list", "not_select"),
    ("select * from raw_payments where payment_id in (select payment_id from glob('*'))", "forbidden_function"),
])
def test_forbidden(sql, expected):
    assert rule(sql) == expected


def test_too_long_and_empty():
    assert rule("select " + "1," * 4000 + "1") == "too_long"
    assert rule("   ") == "empty"
