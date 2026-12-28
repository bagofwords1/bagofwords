import pytest


# ============================================================
# Suite Tests
# ============================================================

@pytest.mark.e2e
def test_create_and_get_suite(create_user, login_user, whoami, get_test_suites, create_test_suite, get_test_suite):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    initial = get_test_suites(user_token=token, org_id=org_id)
    new_suite = create_test_suite(name="E2E Suite", description="End-to-end suite", user_token=token, org_id=org_id)
    assert new_suite["name"] == "E2E Suite"

    after = get_test_suites(user_token=token, org_id=org_id)
    assert isinstance(after, list)
    assert len(after) == len(initial) + 1

    resp = get_test_suite(new_suite["id"], user_token=token, org_id=org_id)
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == new_suite["id"]
    assert data["name"] == "E2E Suite"


@pytest.mark.e2e
def test_get_suite_404(create_user, login_user, whoami, get_test_suite):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    resp = get_test_suite("non-existent-suite-id", user_token=token, org_id=org_id)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Not found"


# ============================================================
# Case Tests
# ============================================================

@pytest.mark.e2e
def test_create_case_and_get(create_user, login_user, whoami, create_test_suite, get_test_cases, create_test_case, get_test_case):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    suite = create_test_suite(name="Cases Suite", user_token=token, org_id=org_id)
    cases_before = get_test_cases(suite["id"], user_token=token, org_id=org_id)
    assert isinstance(cases_before, list)

    case = create_test_case(
        suite_id=suite["id"],
        name="Case 1",
        user_token=token,
        org_id=org_id,
    )
    assert case["name"] == "Case 1"
    assert "prompt_json" in case
    assert case["prompt_json"].get("content") == "Evaluate this output."

    cases_after = get_test_cases(suite["id"], user_token=token, org_id=org_id)
    assert len(cases_after) == len(cases_before) + 1

    resp = get_test_case(case["id"], user_token=token, org_id=org_id)
    assert resp.status_code == 200
    got = resp.json()
    assert got["id"] == case["id"]
    assert got["name"] == "Case 1"
    assert got["suite_id"] == suite["id"]
    assert got["prompt_json"]["content"] == "Evaluate this output."


@pytest.mark.e2e
def test_get_case_404(create_user, login_user, whoami, get_test_case):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    resp = get_test_case("non-existent-case-id", user_token=token, org_id=org_id)
    assert resp.status_code == 404
    assert "Test case not found" in resp.json()["detail"]


# ============================================================
# Test Run Tests with Build System Integration
# ============================================================
# Note: These tests verify the build_id parameter is accepted by the API.
# They don't actually execute agent runs (which require LLM config).

@pytest.mark.e2e
def test_test_run_schema_includes_build_fields(
    create_user, login_user, whoami,
    create_test_suite, create_test_case,
    create_instruction, get_main_build,
    test_client
):
    """Verify TestRun schema accepts build_id and returns build info."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    # Create an instruction to trigger a build
    create_instruction(
        text="Test content for build",
        status="published",
        user_token=token,
        org_id=org_id,
    )

    # Get the main build
    main_build = get_main_build(user_token=token, org_id=org_id)
    assert main_build is not None, "Main build should exist after creating instruction"

    # Create a test suite and case
    suite = create_test_suite(name="Build Test Suite", user_token=token, org_id=org_id)
    case = create_test_case(
        suite_id=suite["id"],
        name="Build Test Case",
        user_token=token,
        org_id=org_id,
    )

    # Verify API accepts build_id in request (even if run fails due to no LLM)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Organization-Id": str(org_id),
    }
    payload = {
        "case_ids": [case["id"]],
        "trigger_reason": "manual",
        "build_id": main_build["id"],  # This should be accepted
    }
    
    # The request should be accepted (200) or fail with LLM config error (not 422 validation error)
    response = test_client.post("/api/tests/runs", json=payload, headers=headers)
    
    # If it succeeds, verify build info is in response
    if response.status_code == 200:
        data = response.json()
        assert "build_id" in data, "Response should include build_id field"
        assert "build_number" in data, "Response should include build_number field"
    else:
        # If it fails, it should be LLM config error, not validation error
        assert response.status_code != 422, f"API should accept build_id parameter, got: {response.json()}"


@pytest.mark.e2e
def test_builds_api_returns_list(
    create_user, login_user, whoami,
    create_instruction, update_instruction,
    get_builds
):
    """Verify builds API returns proper list for test run integration."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    # Create and update instruction to generate builds
    inst = create_instruction(
        text="Initial content",
        status="published",
        user_token=token,
        org_id=org_id,
    )

    # Update to create another build
    update_instruction(
        inst["id"],
        text="Updated content",
        user_token=token,
        org_id=org_id,
    )

    # Get all builds
    builds_response = get_builds(user_token=token, org_id=org_id)
    
    # Handle both list and dict with items
    if isinstance(builds_response, dict) and "items" in builds_response:
        builds = builds_response["items"]
    else:
        builds = builds_response
    
    assert isinstance(builds, list), f"Builds should be a list, got {type(builds)}"
    assert len(builds) >= 2, "Should have at least 2 builds after update"

    # Verify each build has required fields for test run integration
    for build in builds:
        assert "id" in build, "Build should have id"
        assert "build_number" in build, "Build should have build_number"
        assert "is_main" in build, "Build should have is_main flag"


@pytest.mark.e2e
def test_main_build_available_for_test_runs(
    create_user, login_user, whoami,
    create_instruction, get_main_build
):
    """Verify main build is available for test run integration."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    # Create instruction to have a build
    create_instruction(
        text="Test content for build",
        status="published",
        user_token=token,
        org_id=org_id,
    )

    # Get main build
    main_build = get_main_build(user_token=token, org_id=org_id)
    
    assert main_build is not None, "Main build should exist"
    assert "id" in main_build, "Main build should have id"
    assert "build_number" in main_build, "Main build should have build_number"
    assert main_build.get("is_main") == True, "Main build should have is_main=True"


# ============================================================
# Suites Summary Tests
# ============================================================

@pytest.mark.e2e
def test_suites_summary_returns_tests_count(
    create_user, login_user, whoami,
    create_test_suite, create_test_case,
    get_suites_summary
):
    """Verify /tests/suites/summary returns tests_count for each suite."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    # Create a suite with cases
    suite = create_test_suite(name="Summary Test Suite", user_token=token, org_id=org_id)
    
    # Create 3 test cases
    for i in range(3):
        create_test_case(
            suite_id=suite["id"],
            name=f"Case {i+1}",
            user_token=token,
            org_id=org_id,
        )

    # Get suites summary
    summary = get_suites_summary(user_token=token, org_id=org_id)
    
    assert isinstance(summary, list), "Summary should be a list"
    
    # Find our suite
    our_suite = next((s for s in summary if s["id"] == suite["id"]), None)
    assert our_suite is not None, "Our suite should be in summary"
    assert "tests_count" in our_suite, "Suite should have tests_count"
    assert our_suite["tests_count"] == 3, f"Expected 3 tests, got {our_suite['tests_count']}"


@pytest.mark.e2e
def test_suites_summary_empty_suite_has_zero_count(
    create_user, login_user, whoami,
    create_test_suite,
    get_suites_summary
):
    """Verify empty suite has tests_count of 0."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]

    # Create a suite with no cases
    suite = create_test_suite(name="Empty Suite", user_token=token, org_id=org_id)

    # Get suites summary
    summary = get_suites_summary(user_token=token, org_id=org_id)
    
    # Find our suite
    our_suite = next((s for s in summary if s["id"] == suite["id"]), None)
    assert our_suite is not None, "Our suite should be in summary"
    assert our_suite["tests_count"] == 0, "Empty suite should have tests_count of 0"




# ============================================================
# Deletion Tests (soft delete — cases/suites are FK targets of
# test_results, so hard deletes fail once run history exists)
# ============================================================

@pytest.mark.e2e
def test_delete_case_with_results_keeps_run_history(
    create_user, login_user, whoami,
    create_test_suite, create_test_case, get_test_cases, get_test_case,
    create_report, seed_test_result, get_test_run,
    test_client,
):
    """Deleting a case that has TestResult rows must succeed and preserve
    the run history that references it."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    suite = create_test_suite(name="Deletion Suite", user_token=token, org_id=org_id)
    case = create_test_case(suite_id=suite["id"], name="case-with-history", user_token=token, org_id=org_id)
    report = create_report(title="Eval run report", user_token=token, org_id=org_id)
    seeded = seed_test_result(report_id=report["id"], case_id=case["id"], suite_id=suite["id"])

    resp = test_client.delete(f"/api/tests/cases/{case['id']}", headers=headers)
    assert resp.status_code == 200, resp.json()

    # Case is gone from listings and direct fetch...
    cases = get_test_cases(suite["id"], user_token=token, org_id=org_id)
    assert case["id"] not in {c["id"] for c in cases}
    assert get_test_case(case["id"], user_token=token, org_id=org_id).status_code == 404

    # ...but the run that referenced it is still retrievable.
    run_resp = get_test_run(seeded["run_id"], user_token=token, org_id=org_id)
    assert run_resp.status_code == 200, run_resp.json()

    # ...and every result endpoint still names the test it came from.
    run_id, result_id = seeded["run_id"], seeded["result_id"]
    listed = test_client.get(f"/api/tests/runs/{run_id}/results", headers=headers).json()
    single = test_client.get(f"/api/tests/results/{result_id}", headers=headers).json()
    assert [r["case_name"] for r in listed] == ["case-with-history"]
    assert single["case_name"] == "case-with-history"


@pytest.mark.e2e
def test_delete_suite_with_results_keeps_run_history(
    create_user, login_user, whoami,
    create_test_suite, create_test_case, get_test_suites, get_test_suite,
    create_report, seed_test_result, get_test_run,
    test_client,
):
    """Deleting a suite whose cases have TestResult rows must succeed and
    preserve the run history."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    suite = create_test_suite(name="Doomed Suite", user_token=token, org_id=org_id)
    case = create_test_case(suite_id=suite["id"], name="case-a", user_token=token, org_id=org_id)
    report = create_report(title="Eval run report", user_token=token, org_id=org_id)
    seeded = seed_test_result(report_id=report["id"], case_id=case["id"], suite_id=suite["id"])

    resp = test_client.delete(f"/api/tests/suites/{suite['id']}", headers=headers)
    assert resp.status_code == 200, resp.json()

    # Suite is gone from listings and direct fetch...
    suites = get_test_suites(user_token=token, org_id=org_id)
    assert suite["id"] not in {s["id"] for s in suites}
    assert get_test_suite(suite["id"], user_token=token, org_id=org_id).status_code == 404

    # ...but the run that referenced its case is still retrievable.
    run_resp = get_test_run(seeded["run_id"], user_token=token, org_id=org_id)
    assert run_resp.status_code == 200, run_resp.json()
