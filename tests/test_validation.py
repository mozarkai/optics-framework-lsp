import pytest
from lsprotocol.types import DiagnosticSeverity

from optics_framework_lsp.keyword_catalog import CATALOG
from optics_framework_lsp.parser.csv_parser import parse_csv_sources
from optics_framework_lsp.validation import element_refs, validate

TESTS = "file:///w/tests.csv"
MODULES = "file:///w/modules.csv"
ELEMENTS = "file:///w/elements.csv"


def _check(**files: str):
    return validate(parse_csv_sources(list(files.items())))


def test_unknown_module_is_an_error():
    found = _check(**{
        TESTS: "test_case,test_step\nTC,Login\nTC,Missing Module\n",
        MODULES: "module_name,module_step\nLogin,Launch Application\n",
    })
    (diag,) = found[TESTS]
    assert diag.code == "module-not-found"
    assert diag.severity == DiagnosticSeverity.Error
    assert diag.line == 2
    assert "Missing Module" in diag.message


def test_element_refs_in_params_are_checked():
    found = _check(**{
        MODULES: "module_name,module_step,param_1\n"
                 "Login,Press Element,${known}\n"
                 "Login,Press Element,${unknown}\n",
        ELEMENTS: "element_name,element_id\nknown,//a\n",
    })
    (diag,) = found[MODULES]
    assert diag.code == "element-not-found"
    assert "unknown" in diag.message
    assert diag.line == 2


def test_repeating_an_element_with_another_id_is_a_fallback_not_a_duplicate():
    """`_add_or_merge_element` gathers the ids into one list and tries each in turn."""
    found = _check(**{
        ELEMENTS: "element_name,element_id\nbtn,//a\nbtn,btn.png\n",
    })
    assert found.get(ELEMENTS, []) == []


def test_repeating_an_element_with_the_same_id_is_a_warning():
    found = _check(**{
        ELEMENTS: "element_name,element_id\nbtn,//a\nbtn,//a\n",
    })
    assert [d.severity for d in found[ELEMENTS]] == [DiagnosticSeverity.Warning] * 2
    assert {d.code for d in found[ELEMENTS]} == {"duplicate-element"}


def test_only_the_repeated_id_rows_are_flagged():
    found = _check(**{
        ELEMENTS: "element_name,element_id\nbtn,//a\nbtn,//a\nbtn,btn.png\n",
    })
    # Rows 2 and 3 repeat //a; the image on row 4 is a genuine fallback.
    assert [d.line for d in found[ELEMENTS]] == [1, 2]


OTHER_MODULES = "file:///w/more.csv"


def test_a_module_split_by_another_block_is_one_module():
    """`read_modules` keys by name, so rows split apart still merge into one."""
    found = _check(**{
        MODULES: "module_name,module_step\nLogin,Launch Application\n"
                 "Other,Launch Application\nLogin,Launch Application\n",
    })
    assert found == {}

    ast = parse_csv_sources([(MODULES, "module_name,module_step\nLogin,Sleep\n"
                                       "Other,Sleep\nLogin,Sleep\n")])
    (login, other) = ast.modules
    assert (login.name, [s.row for s in login.steps]) == ("Login", [2, 4])
    assert (other.name, [s.row for s in other.steps]) == ("Other", [3])


def test_the_same_module_in_two_files_overwrites_and_is_a_warning():
    # `add_module_definition` assigns, so the second file's definition simply wins.
    found = _check(**{
        MODULES: "module_name,module_step\nLogin,Launch Application\n",
        OTHER_MODULES: "module_name,module_step\nLogin,Launch Application\n",
    })
    assert [d.code for d in found[MODULES]] == ["duplicate-module"]
    assert found[MODULES][0].severity == DiagnosticSeverity.Warning
    assert found[MODULES][0].message == "Duplicate module 'Login', see more.csv line 2"
    assert found[OTHER_MODULES][0].message == "Duplicate module 'Login', see modules.csv line 2"


def test_the_same_test_case_in_two_files_is_a_warning():
    # `merge_dicts` keeps the value from the second source.
    found = _check(**{
        TESTS: "test_case,test_step\nTC,Login\n",
        "file:///w/more_tests.csv": "test_case,test_step\nTC,Login\n",
        MODULES: "module_name,module_step\nLogin,Launch Application\n",
    })
    assert [d.code for d in found[TESTS]] == ["duplicate-test-case"]


def test_an_element_shared_between_two_files_is_the_platform_pattern():
    # Elements merge into one list across files, unlike modules, so this is fine.
    assert _check(**{
        ELEMENTS: "element_name,element_id\nbtn,//ard\n",
        "file:///w/ios.csv": "element_name,element_id\nbtn,//ios\n",
    }) == {}


def test_the_same_locator_in_two_files_is_not_a_duplicate_either():
    # `_add_or_merge_element` dedups across files, so the list ends up with one `//a`.
    # Within one file `read_elements` extends without dedup, which is why that warns.
    assert _check(**{
        ELEMENTS: "element_name,element_id\nbtn,//a\n",
        "file:///w/ios.csv": "element_name,element_id\nbtn,//a\n",
    }) == {}


def test_an_elements_header_without_an_element_id_is_an_error():
    found = _check(**{ELEMENTS: "Element_Name,Element_Locator\nbtn,//a\n"})
    (diag,) = found[ELEMENTS]
    assert (diag.code, diag.severity) == ("csv-misnamed-elements-header", DiagnosticSeverity.Error)


def test_unrecognised_csv_is_left_alone():
    assert _check(**{"file:///w/caps.csv": "device,os\nonly-one-column\n"}) == {}


def test_clean_workspace_has_no_diagnostics():
    assert _check(**{
        TESTS: "test_case,test_step\nTC,Login\n",
        MODULES: "module_name,module_step,param_1\nLogin,Press Element,${btn}\n",
        ELEMENTS: "element_name,element_id\nbtn,//a\n",
    }) == {}


def test_read_data_declares_a_variable():
    found = _check(**{
        MODULES: "module_name,module_step,param_1,param_2\n"
                 "M,Read Data,serial_id,${env_var}\n"
                 "M,Press Element,${serial_id}\n",
        ELEMENTS: "element_name,element_id\nenv_var,ENV:X\n",
    })
    assert found == {}


def test_declaration_written_as_a_placeholder():
    found = _check(**{
        MODULES: "module_name,module_step,param_1,param_2,param_3\n"
                 "M,Date Evaluate,${new_date},${today},+1 day\n"
                 "M,Press Element,${new_date}\n",
        ELEMENTS: "element_name,element_id\ntoday,2020-01-01\n",
    })
    assert found == {}


def test_run_loop_declares_its_loop_variables():
    found = _check(**{
        MODULES: "module_name,module_step,param_1,param_2,param_3\n"
                 "M,Run Loop,Target,mobile_number,${List}\n"
                 "Target,Press Element,${mobile_number}\n",
        ELEMENTS: "element_name,element_id\nList,1|2|3\n",
    })
    assert found == {}


def test_undefined_element_is_now_an_error():
    (diagnostic,) = _check(**{
        MODULES: "module_name,module_step,param_1\nM,Press Element,${nope}\n",
    })[MODULES]
    assert diagnostic.code == "element-not-found"
    assert diagnostic.severity == DiagnosticSeverity.Error


def _targets(modules: str):
    found = validate(parse_csv_sources([("file:///w/m.csv", modules)]))
    return [d.message for d in found.get("file:///w/m.csv", []) if d.code == "module-not-found"]


HEADER = "module_name,module_step,param_1,param_2,param_3,param_4\n"
REAL = "Real,Sleep,1\n"


def test_execute_module_and_run_loop_targets_must_exist():
    assert _targets(HEADER + REAL + "M,Execute Module,Typo\n") == ["Module 'Typo' not found"]
    assert _targets(HEADER + REAL + "M,Run Loop,Typo,2\n") == ["Module 'Typo' not found"]
    assert _targets(HEADER + REAL + "M,Execute Module,Real\n") == []


def test_condition_checks_targets_but_not_conditions():
    # Even params hold a condition, which may be an expression rather than a module.
    assert _targets(HEADER + REAL + "M,Condition,${x} == 5,Real\n") == []
    # Odd params are the module to run.
    assert _targets(HEADER + REAL + "M,Condition,${x} == 5,Typo\n") == [
        "Module 'Typo' not found"
    ]


def test_condition_checks_a_bare_else_target():
    # An odd count means the last param is the else-target, so it is a module.
    assert _targets(HEADER + REAL + "M,Condition,${x} == 5,Real,Typo\n") == [
        "Module 'Typo' not found"
    ]
    assert _targets(HEADER + REAL + "M,Condition,${x} == 5,Real,Real\n") == []


def test_a_whole_variable_target_is_not_a_missing_module():
    """The runner expands a whole `${chosen}` through the elements store before the keyword
    runs, so what it names is a value only the run knows."""
    assert _targets(HEADER + REAL + "M,Execute Module,${chosen}\n") == []
    assert _targets(HEADER + REAL + "M,Run Loop,${chosen},2\n") == []
    assert _targets(HEADER + REAL + "M,Condition,${c},${chosen}\n") == []


def test_an_embedded_variable_in_a_target_is_still_a_missing_module():
    assert _targets(HEADER + REAL + "M,Execute Module,Real ${suffix}\n") == ["Module 'Real ${suffix}' not found"]


def test_blank_cells_do_not_shift_the_target():
    # `read_modules` drops empty cells, so trailing commas must not move the else-target.
    assert _targets(HEADER + REAL + "M,Execute Module,Real,,,\n") == []


SPACED = "module_name,module_step,param_1,param_2\n"


HEADER = "module_name,module_step,param_1,param_2,param_3,param_4\n"


def _arity(step: str):
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + f"M,{step}\n")]), CATALOG)
    return [d.code for d in found.get("file:///w/m.csv", []) if d.code in ("keyword-arity", "keyword-param-repeated")]


@pytest.mark.parametrize("step", [
    "Read Data,serial_id,${env_var}",
    "Read Data,user_id,f.csv,Serial==${s};select=User_ID",
    "Evaluate,total,1 + 1",
    "Date Evaluate,d,2025-04-25,+1 day",
    "Date Evaluate,d,2025-04-25,+1 day,%d %B",
    "Get Text,${a},store_as=price",
])
def test_a_variable_named_in_the_first_param_or_by_store_as_is_a_valid_call(step):
    assert _arity(step) == []


def test_a_second_setup_or_teardown_is_an_error_whatever_its_case():
    found = _check(**{
        TESTS: "test_case,test_step\nSuite Setup,Login\nLogin Setup,Login\nOther suite setup,Login\nCleanup Teardown,Login\nTeardown,Login\nLogin check,Login\n",
        MODULES: "module_name,module_step\nLogin,Launch App\n",
    })
    assert [(d.code, d.row) for d in found[TESTS]] == [("duplicate-wrapper", 4), ("duplicate-wrapper", 6)]


def test_a_name_that_only_contains_setup_is_a_test():
    found = _check(**{
        TESTS: "test_case,test_step\nSetup check,Login\nTeardown notes,Login\nLogin Setup,Login\nOther Setup,Login\n",
        MODULES: "module_name,module_step\nLogin,Launch App\n",
    })
    assert [(d.code, d.row) for d in found[TESTS]] == [("duplicate-wrapper", 5)]


def test_a_run_loop_count_is_read_not_declared():
    modules = "module_name,module_step,param_1,param_2\nBody,Launch App\nM,Run Loop,Body,${n}\nM,Press Element,${n}\n"
    found = validate(parse_csv_sources([("file:///w/m.csv", modules)]), CATALOG)
    assert [d.message for d in found["file:///w/m.csv"]] == [
        "'n' is not a defined element or variable",
        "'n' is not a defined element or variable",
    ]


def test_run_loop_pairs_still_declare_their_variable():
    modules = "module_name,module_step,param_1,param_2,param_3\nBody,Launch App\nM,Run Loop,Body,${n},a|b\nM,Press Element,${n}\n"
    found = validate(parse_csv_sources([("file:///w/m.csv", modules)]), CATALOG)
    assert "file:///w/m.csv" not in found or all(d.code != "element-not-found" for d in found["file:///w/m.csv"])


def test_a_store_as_cell_does_not_change_which_condition_param_is_the_else_target():
    base = "module_name,module_step,param_1,param_2,param_3,param_4\nMod,Launch App\n"
    plain = _codes(base + "M,Condition,${x} == 1,Mod,Missing\n", CATALOG)
    stored = _codes(base + "M,Condition,${x} == 1,Mod,Missing,store_as=r\n", CATALOG)
    assert "module-not-found" in plain and "module-not-found" in stored


@pytest.mark.parametrize("step", [
    "Enter Text,text=Name,John,10",
    "Press Element,text=Login",
    "Press Element,css=#go",
    "Press Element,xpath=//a",
])
def test_a_locator_prefix_first_is_the_element_not_a_named_param(step):
    assert _arity(step) == []
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + f"M,{step}\n")]), CATALOG)
    assert [d.code for d in found.get("file:///w/m.csv", []) if d.code == "keyword-param-repeated"] == []


def test_a_named_text_still_binds_by_name_when_the_element_is_named_too():
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + "M,Enter Text,element=//a,text=hi\n")]), CATALOG)
    assert [d.code for d in found.get("file:///w/m.csv", []) if d.code in ("keyword-param-repeated", "keyword-arity")] == []


def test_padding_inside_the_braces_does_not_change_the_name():
    """optics strips `${ a }` to `a`."""
    found = _check(**{
        MODULES: "module_name,module_step,param_1\nM,Press Element,${ a }\nM,Press Element,${b }\n",
        ELEMENTS: "element_name,element_id\na,//a\nb,//b\n",
    })
    assert found == {}


def test_a_test_case_defined_in_two_files_is_one_wrapper():
    found = _check(**{
        "file:///w/a.csv": "test_case,test_step\nSetup,Login\n",
        "file:///w/b.csv": "test_case,test_step\nSetup,Login\n",
        MODULES: "module_name,module_step\nLogin,Launch App\n",
    })
    assert [d.code for ds in found.values() for d in ds] == ["duplicate-test-case", "duplicate-test-case"]


@pytest.mark.parametrize("step", ["Quit", "Press Element With Index,${x},2"])
def test_a_keyword_only_the_sdk_has_is_not_a_keyword_the_runner_runs(step):
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + f"M,{step}\n")]), CATALOG)
    (diag,) = [d for d in found["file:///w/m.csv"] if d.code == "keyword-not-found"]
    assert "E0402" in diag.message


@pytest.mark.parametrize("step,fragment", [
    ("Assert Presence,${a},5,sometimes", "rule 'sometimes'"),
    ("Assert Presence,${a},any", "timeout_str 'any'"),
    ("Assert Presence,${a},10.5", "timeout_str '10.5'"),
    ("Is Element,${a},hidden,5", "element_state 'hidden'"),
    ("Is Element,${a},visible,soon", "timeout 'soon'"),
    ("Validate Screen,${a},5,none", "rule 'none'"),
])
def test_a_literal_value_optics_refuses_is_an_error(step, fragment):
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + f"M,{step}\n")]), CATALOG)
    (diag,) = [d for d in found["file:///w/m.csv"] if d.code == "keyword-param-value"]
    assert fragment in diag.message and diag.severity == DiagnosticSeverity.Error


def test_a_scroll_direction_optics_ignores_is_a_warning():
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + "M,Scroll,sideways\n")]), CATALOG)
    (diag,) = [d for d in found["file:///w/m.csv"] if d.code == "keyword-param-value"]
    assert diag.severity == DiagnosticSeverity.Warning


@pytest.mark.parametrize("step", [
    "Assert Presence,${a},5,ALL",
    "Assert Presence,${a},${t},${r}",
    "Is Element,${a},Checked,5",
    "Scroll,down",
])
def test_a_valid_or_variable_value_is_not_reported(step):
    found = validate(parse_csv_sources([("file:///w/m.csv", HEADER + f"M,{step}\n")]), CATALOG)
    assert not [d for d in found.get("file:///w/m.csv", []) if d.code == "keyword-param-value"]


POPUPS = "file:///w/popup_rules.json"


def _popups(text: str, modules: str = "module_name,module_step\nDismiss,Launch App\n"):
    from optics_framework_lsp.parser import parse_sources

    found = validate(parse_sources([(MODULES, modules), (POPUPS, text)]))
    return [(d.code, d.severity, d.message) for d in found.get(POPUPS, [])]


GOOD_RULE = (
    '[{"name": "Rate us", "detect": {"text_contains": ["Rate"]}, '
    '"action": {"type": "tap", "target": "Not now"}}]'
)


def test_a_valid_popup_rules_file_is_clean():
    assert _popups(GOOD_RULE) == []


def test_an_object_instead_of_a_list_stops_the_run():
    (code, severity, message) = _popups('{"name": "x"}')[0]
    assert (code, severity) == ("popup-rules-invalid", DiagnosticSeverity.Error)
    assert "expected a list of rules" in message and "E0501" in message


def test_a_rule_optics_refuses_is_reported_with_the_field():
    rule = '[{"name": "Rate us", "detect": {}, "action": {"type": "tap"}, "then": "later"}]'
    messages = [m for _, _, m in _popups(rule)]
    assert any("detect needs text_contains" in m for m in messages)
    assert any("action 'tap' needs a target" in m for m in messages)
    assert any("then: Input should be" in m for m in messages)


def test_retry_step_without_an_action_is_refused_unless_the_rule_is_sensitive():
    rule = '[{"name": "Rate us", "detect": {"text_contains": ["Rate"]}}]'
    assert any("retry_step needs an action" in m for _, _, m in _popups(rule))
    sensitive = '[{"name": "Rate us", "sensitive": true, "detect": {"text_contains": ["Rate"]}}]'
    assert _popups(sensitive) == []


def test_malformed_json_and_duplicate_names_are_reported():
    assert "cannot read popup rules" in _popups("[{")[0][2]
    twice = GOOD_RULE[:-1] + ", " + GOOD_RULE[1:]
    assert any("rule names must be unique" in m for _, _, m in _popups(twice))


def test_a_module_action_names_a_module_that_has_to_exist():
    rule = '[{"name": "Promo", "detect": {"text_contains": ["Sale"]}, "action": {"type": "module", "target": "%s"}}]'
    assert _popups(rule % "Dismiss") == []
    ((code, _, message),) = _popups(rule % "Nope")
    assert code == "module-not-found" and "Promo" in message


def _codes(modules: str, catalog=None):
    found = validate(parse_csv_sources([("file:///w/m.csv", modules)]), catalog)
    return [d.code for d in found.get("file:///w/m.csv", [])]


def test_keyword_spelling_variants_are_not_an_error():
    """`_execute_single_keyword` collapses whitespace and keys `keyword_map` by the Python
    method names, so the runner accepts every one of these."""
    from optics_framework_lsp.keyword_catalog import Keyword

    catalog = {"press element": Keyword(required=1, variadic=False, params=["element"])}
    for step in ("Press Element", "Press  Element", "press element", "PRESS ELEMENT",
                 "press_element", "Press_Element", "PRESS_ELEMENT"):
        assert _codes(SPACED + f"M,{step},x\n", catalog) == [], step


def test_the_underscore_form_still_resolves_its_module_params():
    # run_loop went unrecognised, so module_args was empty and this typo went unreported.
    modules = SPACED + "M,run_loop,Type One Nmae,name\n"
    assert "module-not-found" in _codes(modules, CATALOG)


def test_extra_spaces_do_not_hide_a_declaration():
    # Read Data binds serial_id, so ${serial_id} below must not be element-not-found.
    modules = SPACED + "M,Read  Data,serial_id,f.csv\nM,Press Element,${serial_id}\n"
    assert "element-not-found" not in _codes(modules)


def test_a_row_repeated_with_all_its_locators_is_a_warning():
    found = _check(**{
        ELEMENTS: "element_name,element_id,element_id_text\nbtn,//a,Save\nbtn,//a,Save\n",
    })
    assert [d.code for d in found[ELEMENTS]] == ["duplicate-element"] * 2


def test_rows_sharing_only_their_first_locator_are_still_fallbacks():
    # `//a` twice, but the text fallback differs, so the pair is not a plain repeat.
    found = _check(**{
        ELEMENTS: "element_name,element_id,element_id_text\nbtn,//a,Save\nbtn,//a,Cancel\n",
    })
    assert found.get(ELEMENTS, []) == []


def test_a_short_row_and_a_whitespace_line_are_not_reported():
    """`csv_rows` pads a short row, and a row without its name or step is skipped."""
    found = _check(**{
        TESTS: "test_case,test_step\nTC,Login\nSHORT\n   \n",
        MODULES: "module_name,module_step\nLogin,Launch App\nSHORT\n",
        ELEMENTS: "element_name,element_id\nbtn,//a\nSHORT\n",
    })
    assert found == {}


def test_a_param_past_the_header_counts_toward_the_keyword():
    """`Is Element` needs its timeout; the cell past the two param columns is it."""
    assert _codes("module_name,module_step,param_1,param_2\nM,Is Element,${x},invisible,10\n", CATALOG) == [
        "element-not-found"
    ]


def test_a_test_step_past_the_header_is_checked():
    found = _check(**{
        TESTS: "test_case,test_step\nTC,Login,Missing Module\n",
        MODULES: "module_name,module_step\nLogin,Launch App\n",
    })
    assert [d.code for d in found[TESTS]] == ["module-not-found"]


def test_an_embedded_ref_is_a_reference_wherever_the_runner_substitutes_it():
    """The runner substitutes ${name} inside any param and fails on an unknown name."""
    found = _check(**{
        MODULES:
            "module_name,module_step,param_1,param_2,param_3\n"
            # Whole-cell: always a reference, whatever the keyword.
            "M,Press Element,${whole}\n"
            "M,Enter Text,${known},hello ${embedded_plain}\n"
            # Read Data's query, Evaluate's expression, Condition's condition: substituted.
            "M,Read Data,out,f.csv,age == ${embedded_query}\n"
            "M,Evaluate,total,${embedded_expr} + 1\n"
            "M,Condition,${embedded_cond} > 1,Target\n",
        ELEMENTS: "element_name,element_id\nknown,//a\nTarget,//b\n",
    })
    missing = {d.message.split("'")[1] for d in found[MODULES] if d.code == "element-not-found"}
    assert missing == {"whole", "embedded_plain", "embedded_query", "embedded_expr", "embedded_cond"}


def test_a_ref_in_the_step_name_cell_is_a_missing_keyword_not_a_missing_element():
    """The runner looks that cell up in keyword_map, so `${x}` there never resolves as an
    element. Real suites hold pasted Robot Framework lines in this column."""
    found = validate(
        parse_csv_sources([
            (MODULES, "module_name,module_step,param_1\nM,${letter}  Set Variable  ${other},\n"),
        ]),
        CATALOG,
    )
    assert [d.code for d in found[MODULES]] == ["keyword-not-found"]


def test_element_refs_yields_only_the_cells_the_runner_resolves():
    """A bound param is a declaration, not a reference; a Condition target is a module name
    `execute_module` looks up literally, not an expression `_resolve_condition` scans."""
    def refs(body):
        return sorted(n for _, _, n in element_refs(parse_csv_sources([(MODULES, body)])))

    assert refs(
        "module_name,module_step,param_1,param_2,param_3\n"
        "M,Read Data,${out},f.csv,age == ${q}\n"
    ) == ["q"]
    assert refs(
        "module_name,module_step,param_1,param_2\n"
        "M,Condition,${cond} > 1,Do ${notaref}\n"
    ) == ["cond"]


def test_store_as_binds_a_name_and_is_not_a_keyword_param():
    """The runner drops the store_as cell before binding params."""
    found = validate(
        parse_csv_sources([
            (MODULES,
             "module_name,module_step,param_1,param_2\n"
             "M,Get Text,${btn},store_as=bal\n"
             "M,Get Text,store_as=${total},${btn}\n"
             "M,Enter Text,${btn},${bal}\n"
             "M,Press Element,(//row)[${total}]\n"
             "M,Press Element,(//row)[${typo}]\n"),
            (ELEMENTS, "element_name,element_id\nbtn,//a\n"),
        ]),
        CATALOG,
    )
    assert [(d.code, d.line) for d in found[MODULES]] == [("element-not-found", 5)]


def test_a_doubled_dollar_is_a_literal_not_a_reference():
    found = validate(parse_csv_sources([(MODULES, "module_name,module_step,param_1\nM,Press Element,//*[@text='$${literal}']\n")]), CATALOG)
    assert found.get(MODULES, []) == []


def test_date_evaluate_reads_names_inside_its_expression_and_read_data_only_in_its_query():
    """optics substitutes Date Evaluate's params; Read Data substitutes only its own query."""
    found = validate(
        parse_csv_sources([(
            MODULES,
            "module_name,module_step,param_1,param_2,param_3\n"
            "M,Date Evaluate,${due},2025-04-25,+${typo} days\n"
            "M,Read Data,${row},${dir}/people.csv,name == ${missing}\n",
        )]),
        CATALOG,
    )
    assert [(d.code, d.line) for d in found[MODULES]] == [("element-not-found", 1), ("element-not-found", 2)]
    assert [d.message for d in found[MODULES]] == ["'typo' is not a defined element or variable", "'missing' is not a defined element or variable"]


def _scoped(test_cases: str, modules: str):
    found = validate(
        parse_csv_sources([
            (TESTS, "test_case,test_step\n" + test_cases),
            (MODULES, "module_name,module_step,param_1,param_2\n" + modules),
            (ELEMENTS, "element_name,element_id\nbtn,//a\n"),
        ]),
        CATALOG,
    )
    return [(d.code, d.line) for d in found.get(MODULES, [])]


def test_a_stored_name_reaches_every_test_case():
    """The engine keeps store_as values for the whole run."""
    assert _scoped("TC1,Store\nTC2,Use\n",
                   "Store,Get Text,${btn},store_as=bal\nUse,Enter Text,${btn},${bal}\n") == []


def test_store_as_needs_a_name_and_a_keyword_that_returns_something():
    assert _scoped("", "M,Get Text,${btn},store_as=\nM,Press Element,${btn},store_as=done\n") == [
        ("store-as-empty", 1), ("store-as-no-value", 2)]
