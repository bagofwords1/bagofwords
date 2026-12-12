"""Date-range parameters: the mistakes generated dashboard code makes.

Two real failures, each repeated until the run gave up:
- a parameter declared with the STRING "null" as its default (meant: no
  default, i.e. "All"), so with nothing picked the code received "null";
- `calendar_date_bounds('date_range')`: the parameter's name passed instead
  of `params['date_range']`.
"""

import pytest

from app.ai.code_execution.query_params import (
    ParamError,
    calendar_date_bounds,
    coerce_param_value,
    resolve_param_values,
)
from app.schemas.param_schema import ParamSpec, parse_param_specs


# ---------------------------------------------------------------------------
# "null"-spelled defaults and values mean "All"
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("token", ["null", "None", "none", "  null  "])
def test_null_spelled_default_is_no_default(token):
    assert ParamSpec(name="date_range", type="date_range", default=token).default is None


def test_declaration_with_string_null_defaults_resolves_to_all():
    # The exact declarations a model produced.
    specs = parse_param_specs([
        {"name": "date_range", "type": "date_range", "default": "null", "required": False, "source": "input"},
        {"name": "country", "type": "string", "default": "null", "required": False, "source": "input"},
    ])
    params = resolve_param_values(specs, None)
    assert params == {"date_range": None, "country": None}
    assert calendar_date_bounds(params["date_range"]) == (None, None)


@pytest.mark.parametrize("ptype", ["string", "number", "date", "date_range", "id", "list"])
def test_submitted_null_string_means_all_for_every_type(ptype):
    assert coerce_param_value(ParamSpec(name="p", type=ptype), "null") is None


def test_stored_legacy_null_default_resolves_to_all():
    # A spec built without validation (e.g. an old stored row) still means "All".
    spec = ParamSpec.model_construct(name="date_range", type="date_range", default="null",
                                     required=False, source="input", strict_options=False, options=None)
    assert resolve_param_values([spec], None) == {"date_range": None}


def test_real_defaults_are_kept():
    assert ParamSpec(name="country", default="Nullarbor").default == "Nullarbor"
    assert ParamSpec(name="country", default="").default == ""
    rng = {"from": "2024-01-01", "to": "2024-01-31"}
    assert ParamSpec(name="date_range", type="date_range", default=rng).default == rng
    assert resolve_param_values([ParamSpec(name="country", default="FR")], None) == {"country": "FR"}


def test_required_param_given_null_string_is_still_missing():
    with pytest.raises(ParamError, match="required"):
        coerce_param_value(ParamSpec(name="country", required=True), "null")


# ---------------------------------------------------------------------------
# calendar_date_bounds as generated code receives it
# ---------------------------------------------------------------------------

from app.ai.code_execution.sandbox.namespace import invoke_generate_df  # noqa: E402

_PICKED = {"from": "2024-06-01", "to": "2024-06-30"}


def _bounds_in_generated_code(params, arg):
    """Run generated code that calls the injected helper with `arg`."""
    def generate_df(ds_clients, excel_files, params, calendar_date_bounds):
        return calendar_date_bounds(arg(params))
    return invoke_generate_df(generate_df, {}, [], None, params=params)


def test_helper_given_the_param_name_reads_that_params_value():
    # The exact call a model wrote: the name, not params['date_range'].
    assert _bounds_in_generated_code({"date_range": _PICKED}, lambda p: "date_range") == ("2024-06-01", "2024-07-01")


def test_helper_given_the_param_name_with_nothing_picked_is_all():
    assert _bounds_in_generated_code({"date_range": None}, lambda p: "date_range") == (None, None)


def test_helper_name_lookup_works_for_any_declared_param_name():
    assert _bounds_in_generated_code({"window": {"from": "2024-01-31"}}, lambda p: "window") == ("2024-01-31", None)


@pytest.mark.parametrize(("value", "expected"), [
    (_PICKED, ("2024-06-01", "2024-07-01")),
    ({"to": "2024-02-29"}, (None, "2024-03-01")),
    (None, (None, None)),
])
def test_helper_given_the_value_is_unchanged(value, expected):
    assert _bounds_in_generated_code({"date_range": value}, lambda p: p["date_range"]) == expected


def test_helper_given_a_string_that_is_not_a_param_name_still_fails():
    with pytest.raises(ParamError):
        _bounds_in_generated_code({"date_range": _PICKED}, lambda p: "window")


def test_helper_without_params_still_fails_on_a_name():
    def generate_df(ds_clients, excel_files, calendar_date_bounds):
        return calendar_date_bounds("date_range")
    with pytest.raises(ParamError):
        invoke_generate_df(generate_df, {}, [], None)


def test_helper_name_lookup_inside_the_sandbox():
    from app.ai.code_execution.sandbox.runner import SandboxJob, run_job

    code = """
def generate_df(ds_clients, excel_files, params, calendar_date_bounds):
    start, stop = calendar_date_bounds('date_range')
    return pd.DataFrame({'start': [start], 'stop': [stop]})
"""
    df = run_job(SandboxJob(mode="data", code=code, params={"date_range": _PICKED})).df
    assert (df.loc[0, "start"], df.loc[0, "stop"]) == ("2024-06-01", "2024-07-01")


# ---------------------------------------------------------------------------
# The coder's instruction names the real param, not a placeholder
# ---------------------------------------------------------------------------

from app.ai.code_execution.query_params import calendar_bounds_call  # noqa: E402


def test_instruction_names_the_declared_date_range_param():
    specs = [ParamSpec(name="country"), ParamSpec(name="date_range", type="date_range")]
    assert calendar_bounds_call(specs) == "calendar_date_bounds(params['date_range'])"


def test_instruction_names_every_declared_date_range_param():
    specs = [ParamSpec(name="ordered", type="date_range"), ParamSpec(name="shipped", type="date_range")]
    call = calendar_bounds_call(specs)
    assert "calendar_date_bounds(params['ordered'])" in call
    assert "calendar_date_bounds(params['shipped'])" in call


@pytest.mark.parametrize("specs", [[], None, [ParamSpec(name="country")]])
def test_instruction_without_a_date_range_param_has_no_copyable_name(specs):
    call = calendar_bounds_call(specs)
    assert call.startswith("calendar_date_bounds(params[<")
    assert "'" not in call


# ---------------------------------------------------------------------------
# The error says what was received, so the code can be corrected
# ---------------------------------------------------------------------------

def test_name_passed_as_value_error_shows_it_and_how_to_fix_it():
    with pytest.raises(ParamError) as exc:
        calendar_date_bounds("date_range")
    assert str(exc.value) == (
        "param 'date_range': expected {'from': 'YYYY-MM-DD', 'to': 'YYYY-MM-DD'} or null; "
        "got the string 'date_range'. Pass params['date_range'], not the name."
    )


@pytest.mark.parametrize("value", ["2024-01-01..2024-01-31", ["2024-01-01", "2024-01-31"], {"start": "2024-01-01"}])
def test_wrong_shape_error_shows_the_received_value(value):
    with pytest.raises(ParamError) as exc:
        coerce_param_value(ParamSpec(name="window", type="date_range"), value)
    message = str(exc.value)
    assert message.startswith("param 'window': expected {'from': 'YYYY-MM-DD', 'to': 'YYYY-MM-DD'} or null; got ")
    assert repr(value) in message
    assert "not the name" not in message


def test_wrong_shape_error_truncates_long_values():
    with pytest.raises(ParamError) as exc:
        calendar_date_bounds("x" * 500)
    assert "x" * 61 not in str(exc.value)
    assert len(str(exc.value)) < 250
