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
