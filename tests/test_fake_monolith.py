from http import HTTPStatus

import httpx
import pytest

from tests.monolith import (
    FakeMonolith,
    Json,
    MeetingAccessAnswer,
    NotAnAnswerOfTheMonolithError,
    Sample,
    sample_of,
)


def owners_permissions() -> list[Json]:
    """As the monolith's sample of a member, the owner of a workspace, holds them."""
    return [
        "view",
        "manage_workspace",
        "work_on_tasks",
        "delete_tasks",
        "manage_billing",
        "host_meetings",
    ]


def test_a_sample_is_read_with_the_status_and_the_body_the_monolith_answers() -> None:
    assert sample_of(MeetingAccessAnswer.MEMBER) == Sample(
        status=HTTPStatus.OK,
        body={"permissions": owners_permissions(), "limits": {"participants": 3, "minutes": 40}},
    )
    assert sample_of(MeetingAccessAnswer.SERVICE_TOKEN_REFUSED) == Sample(
        status=HTTPStatus.UNAUTHORIZED,
        body={
            "jsonapi": {"version": "1.1"},
            "errors": [{"status": "401", "detail": "Unauthorized."}],
        },
    )


@pytest.mark.parametrize("answer", list(MeetingAccessAnswer))
def test_every_answer_has_a_sample_with_200_or_401(answer: MeetingAccessAnswer) -> None:
    assert sample_of(answer).status in {HTTPStatus.OK, HTTPStatus.UNAUTHORIZED}


@pytest.mark.parametrize(
    ("answer", "values", "body"),
    [
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"permissions": ["view"]},
            {"permissions": ["view"], "limits": {"participants": 3, "minutes": 40}},
            id="a list of the same type",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": {"minutes": 120}},
            {"permissions": owners_permissions(), "limits": {"participants": 3, "minutes": 120}},
            id="a nested field, its neighbours kept",
        ),
        pytest.param(
            MeetingAccessAnswer.NOT_A_MEMBER,
            {"permissions": []},
            {"permissions": [], "limits": None},
            id="an empty list by an empty list",
        ),
        pytest.param(
            MeetingAccessAnswer.SERVICE_TOKEN_REFUSED,
            {"errors": [{"detail": "Unauthorized!"}]},
            {
                "jsonapi": {"version": "1.1"},
                "errors": [{"status": "401", "detail": "Unauthorized!"}],
            },
            id="an object of a list, as the sample's first",
        ),
    ],
)
def test_a_value_the_sample_holds_is_replaced_by_one_of_its_type(
    answer: MeetingAccessAnswer, values: dict[str, Json], body: Json
) -> None:
    sample = sample_of(answer)

    replaced = sample.replacing(values)

    assert replaced == Sample(status=sample.status, body=body)
    assert sample == sample_of(answer)


@pytest.mark.parametrize(
    ("answer", "values", "refusal"),
    [
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"role": "owner"},
            "the sample holds no field role",
            id="an unknown field",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": {"seats": 5}},
            "limits: the sample holds no field seats",
            id="an unknown nested field",
        ),
        pytest.param(
            MeetingAccessAnswer.SERVICE_TOKEN_REFUSED,
            {"errors": [{"code": "service_token_refused"}]},
            "errors.0: the sample holds no field code",
            id="an unknown field of an object of a list",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"permissions": "view"},
            "permissions: the sample holds an array, not a string",
            id="another type",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": {"minutes": "40"}},
            "limits.minutes: the sample holds an integer, not a string",
            id="another type nested",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": {"minutes": True}},
            "limits.minutes: the sample holds an integer, not a boolean",
            id="a boolean for an integer",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": {"minutes": 40.5}},
            "limits.minutes: the sample holds an integer, not a number",
            id="a fraction for an integer",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"permissions": ["view", 1]},
            "permissions.1: the sample holds a string, not an integer",
            id="an element of another type",
        ),
        pytest.param(
            MeetingAccessAnswer.MEMBER,
            {"limits": None},
            "limits: the sample holds an object, not null",
            id="null for an object",
        ),
        pytest.param(
            MeetingAccessAnswer.NOT_A_MEMBER,
            {"limits": {"participants": 3, "minutes": 40}},
            "limits: the sample holds null, not an object",
            id="an object for null",
        ),
        pytest.param(
            MeetingAccessAnswer.NOT_A_MEMBER,
            {"permissions": ["view"]},
            "permissions: the sample's list is empty, so the type of its elements is unknown",
            id="elements into an empty list",
        ),
    ],
)
def test_a_field_the_sample_does_not_hold_or_a_value_of_another_type_is_refused(
    answer: MeetingAccessAnswer, values: dict[str, Json], refusal: str
) -> None:
    with pytest.raises(NotAnAnswerOfTheMonolithError) as refused:
        sample_of(answer).replacing(values)

    assert str(refused.value) == refusal


def answer_of(monolith: FakeMonolith) -> Sample:
    response = httpx.get(
        f"{monolith.url}/internal/v1/workspaces/any/meeting-access", trust_env=False
    )
    return Sample(status=HTTPStatus(response.status_code), body=response.json())


def test_the_fake_answers_a_stranger_until_told_otherwise(monolith: FakeMonolith) -> None:
    assert answer_of(monolith) == sample_of(MeetingAccessAnswer.NOT_A_MEMBER)


def test_the_fake_answers_a_members_permissions_with_the_samples_limits(
    monolith: FakeMonolith,
) -> None:
    monolith.answers_permissions("view", "host_meetings")

    assert answer_of(monolith) == Sample(
        status=HTTPStatus.OK,
        body={
            "permissions": ["view", "host_meetings"],
            "limits": {"participants": 3, "minutes": 40},
        },
    )


def test_the_fake_answers_no_permissions_as_it_answers_a_stranger(monolith: FakeMonolith) -> None:
    monolith.answers_permissions("view")
    monolith.answers_permissions()

    assert answer_of(monolith) == sample_of(MeetingAccessAnswer.NOT_A_MEMBER)


def test_the_fake_refuses_a_members_token_with_its_sample(monolith: FakeMonolith) -> None:
    monolith.refuses_the_members_token()

    assert answer_of(monolith) == sample_of(MeetingAccessAnswer.MEMBERS_TOKEN_REFUSED)


def test_the_fake_refuses_the_service_token_with_its_sample(monolith: FakeMonolith) -> None:
    monolith.refuses_the_service_token()

    assert answer_of(monolith) == sample_of(MeetingAccessAnswer.SERVICE_TOKEN_REFUSED)


def test_the_fake_answers_a_sample_it_is_given(monolith: FakeMonolith) -> None:
    sample = sample_of(MeetingAccessAnswer.MEMBER_WITHOUT_LIMITS).replacing(
        {"permissions": ["view"]}
    )

    monolith.answers_with(sample)

    assert answer_of(monolith) == sample
