"""People management from the admin page: add, link, approve, roles, deactivate."""
from fastapi.testclient import TestClient

from app import access, messages as msg
from app.main import app
from tests.world import TOOLROOM

AUTH = ("admin", "test-key")


def _client():
    return TestClient(app)


def _url(world, path=""):
    return f"/admin/{world.company.id}/people{path}"


def test_add_person_link_start_approve(world):
    client = _client()
    added = client.post(_url(world), auth=AUTH, json={"name": "  Kavita  Rao ", "roles": {"QC": "worker"}})
    assert added.status_code == 200
    person = added.json()
    assert person["name"] == "Kavita Rao" and person["status"] == "invited"
    assert person["roles"] == {"QC": "worker"} and person["warning"] is None

    link = client.post(_url(world, f"/{person['id']}/link"), auth=AUTH).json()["link"]
    world.dm("Kavita Rao", f"/start {link.split('start=')[1]}")
    listed = {p["name"]: p for p in client.get(_url(world), auth=AUTH).json()}
    assert listed["Kavita Rao"]["status"] == "pending" and listed["Kavita Rao"]["telegram_linked"]

    assert client.post(_url(world, f"/{person['id']}/approve"), auth=AUTH).json() == {"status": "active"}
    world.pump()
    assert any("Namaste Kavita Rao" in text for text in world.messages_to("Kavita Rao"))


def test_add_person_rejects_duplicates_and_unknown_teams(world):
    client = _client()
    assert client.post(_url(world), auth=AUTH, json={"name": "ramesh"}).status_code == 409
    assert client.post(_url(world), auth=AUTH, json={"name": "New", "roles": {"Paint": "worker"}}).status_code == 422
    assert client.post(_url(world), auth=AUTH, json={"name": "New", "roles": {"QC": "boss"}}).status_code == 422
    assert client.post(_url(world), auth=AUTH, json={"name": "   "}).status_code == 422
    assert {p["name"] for p in client.get(_url(world), auth=AUTH).json()} >= {"Ramesh"}
    assert "New" not in {p["name"] for p in client.get(_url(world), auth=AUTH).json()}


def test_add_person_warns_about_a_shared_first_name(world):
    response = _client().post(_url(world), auth=AUTH, json={"name": "Ramesh Kumar"})
    assert "Ramesh" in response.json()["warning"]


def test_make_supervisor_and_remove_from_team(world):
    world.enroll("Anil Kapoor", "Ramesh")
    client = _client()
    ramesh = world.person("Ramesh").id
    edited = client.patch(_url(world, f"/{ramesh}"), auth=AUTH,
                          json={"roles": {"Toolroom": "supervisor", "QC": "worker"}})
    assert edited.json()["roles"] == {"Toolroom": "supervisor", "QC": "worker"}
    world.s.expire_all()
    assert access.is_supervisor(world.person("Ramesh"))

    edited = client.patch(_url(world, f"/{ramesh}"), auth=AUTH, json={"roles": {"QC": "worker"}})
    assert edited.json()["roles"] == {"QC": "worker"}
    world.s.expire_all()
    assert not access.is_supervisor(world.person("Ramesh"))


def test_admin_flag_changes_upload_rights(world):
    ramesh = world.person("Ramesh").id
    _client().patch(_url(world, f"/{ramesh}"), auth=AUTH, json={"is_admin": True})
    world.s.expire_all()
    assert access.can_upload(world.person("Ramesh"))


def test_deactivated_person_loses_access_and_is_told(world):
    world.enroll("Anil Kapoor", "Vikram", "Ramesh")
    client = _client()
    ramesh = world.person("Ramesh").id
    assert client.post(_url(world, f"/{ramesh}/deactivate"), auth=AUTH).json() == {"status": "inactive"}
    world.s.expire_all()
    assert not access.can_see(world.person("Ramesh"), access.label())
    assert world.ctx().find_person("Ramesh") is None

    world.dm("Ramesh", "mere kaam?")
    assert world.messages_to("Ramesh")[-1] == msg.DEACTIVATED

    assert client.post(_url(world, f"/{ramesh}/reactivate"), auth=AUTH).json() == {"status": "active"}
    world.s.expire_all()
    assert world.ctx().find_person("Ramesh") is not None


def test_rejecting_a_pending_person_and_reactivating_without_telegram(world):
    client = _client()
    added = client.post(_url(world), auth=AUTH, json={"name": "Kavita"}).json()
    client.post(_url(world, f"/{added['id']}/deactivate"), auth=AUTH)
    assert client.post(_url(world, f"/{added['id']}/reactivate"), auth=AUTH).json() == {"status": "invited"}
    assert client.post(_url(world, f"/{added['id']}/approve"), auth=AUTH).status_code == 409


def test_link_only_for_people_who_have_not_joined(world):
    world.enroll("Ramesh")
    assert _client().post(_url(world, f"/{world.person('Ramesh').id}/link"), auth=AUTH).status_code == 409


def test_the_last_active_owner_stays(world):
    world.enroll("Anil Kapoor")
    client = _client()
    owner = world.person("Anil Kapoor").id
    assert client.post(_url(world, f"/{owner}/deactivate"), auth=AUTH).status_code == 409
    assert client.patch(_url(world, f"/{owner}"), auth=AUTH, json={"is_owner": False}).status_code == 409

    world.enroll("Vikram")
    client.patch(_url(world, f"/{world.person('Vikram').id}"), auth=AUTH, json={"is_owner": True})
    assert client.post(_url(world, f"/{owner}/deactivate"), auth=AUTH).status_code == 200


def test_people_of_another_company_are_not_reachable(world, session):
    from app.models import Company
    other = Company(name="Other", policy={})
    session.add(other)
    session.commit()
    ramesh = world.person("Ramesh").id
    client = _client()
    assert client.patch(f"/admin/{other.id}/people/{ramesh}", auth=AUTH, json={"is_admin": True}).status_code == 404
    assert client.post(f"/admin/{other.id}/people/{ramesh}/deactivate", auth=AUTH).status_code == 404
    assert client.get("/admin/nope/people", auth=AUTH).status_code == 404


def test_cross_site_button_presses_are_refused(world):
    client = _client()
    url = _url(world, f"/{world.person('Ramesh').id}/deactivate")
    assert client.post(url, auth=AUTH, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post(url, auth=AUTH, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post(url, auth=AUTH, headers={"origin": "http://testserver",
                                                "sec-fetch-site": "same-origin"}).status_code == 200


def test_page_has_the_people_section_and_escapes_names(world):
    client = _client()
    client.post(_url(world), auth=AUTH, json={"name": "</script><script>alert(1)</script>"})
    page = client.get(f"/admin/{world.company.id}", auth=AUTH).text
    assert 'id="people-table"' in page and "Add person" in page
    data = page.split('id="people-data" type="application/json">')[1].split("</script>")[0]
    assert "<" not in data and "alert(1)" in data


def test_people_section_works_with_a_group_message_after_role_change(world):
    """A new supervisor's assignment goes through on their next message."""
    world.enroll("Anil Kapoor", "Ramesh", "Harish")
    _client().patch(_url(world, f"/{world.person('Ramesh').id}"), auth=AUTH,
                    json={"roles": {"Toolroom": "supervisor"}})
    world.s.expire_all()
    world.script("Harish, kal tak polish", intent="task_assignment", tasks=[{
        "title": "polish", "assignee_name": "Harish", "deadline_iso": world.tomorrow()}])
    world.group("Ramesh", TOOLROOM, "Harish, kal tak polish")
    world.tap_button("Ramesh")
    assert [t.title for t in world.tasks()] == ["polish"]


def test_safety_keywords_edit_takes_effect(world):
    world.enroll_all()
    client = _client()
    url = f"/admin/{world.company.id}/safety/keywords"
    saved = client.put(url, auth=AUTH, json={"keywords": ["  Boiler  Phata ", "boiler phata", "", "dhuan"]})
    assert saved.status_code == 200 and saved.json()["keywords"] == ["Boiler Phata", "dhuan"]
    assert client.put(url, auth=AUTH, json={"keywords": ["ag"]}).status_code == 422
    assert client.get(f"/admin/{world.company.id}/safety", auth=AUTH).json()["keywords"] == ["Boiler Phata", "dhuan"]

    world.s.expire_all()  # the worker opens a fresh session per loop; the test reuses one
    world.group("Ramesh", TOOLROOM, "bhai boiler phata idhar")
    assert any("SAFETY" in m for m in world.messages_to("Vikram"))

    client.put(url, auth=AUTH, json={"keywords": ["dhuan"]})
    world.s.expire_all()
    before = len(world.messages_to("Vikram"))
    world.group("Ramesh", TOOLROOM, "boiler phata phir se")
    assert not any("SAFETY" in m for m in world.messages_to("Vikram")[before:])


def test_page_has_the_safety_section_and_escapes_keywords(world):
    client = _client()
    client.put(f"/admin/{world.company.id}/safety/keywords", auth=AUTH, json={"keywords": ["</script><b>x"]})
    page = client.get(f"/admin/{world.company.id}", auth=AUTH).text
    assert "Safety keywords" in page
    data = page.split('id="safety-data" type="application/json">')[1].split("</script>")[0]
    assert "<" not in data


def test_one_owner_making_someone_owner_hands_it_over(world):
    world.enroll("Anil Kapoor", "Vikram")
    client = _client()
    vikram = world.person("Vikram").id
    assert client.patch(_url(world, f"/{vikram}"), auth=AUTH, json={"is_owner": True}).status_code == 200
    owners = [p["name"] for p in client.get(_url(world), auth=AUTH).json() if p["is_owner"]]
    assert owners == ["Vikram"]


def test_owner_goes_only_to_someone_who_has_joined(world):
    world.enroll("Anil Kapoor")
    client = _client()
    ramesh = world.person("Ramesh").id  # invited, not yet on Telegram
    assert client.patch(_url(world, f"/{ramesh}"), auth=AUTH, json={"is_owner": True}).status_code == 409
    assert client.post(_url(world), auth=AUTH, json={"name": "Kavita", "is_owner": True}).status_code == 409


def test_seed_with_two_owners_is_refused(session):
    import pytest
    from app.ai.fake import FakeAI
    from app.setup import load_company
    import tempfile, yaml
    data = {"name": "Two Owners", "timezone": "Asia/Kolkata", "teams": ["A"],
            "people": [{"name": "X", "owner": True}, {"name": "Y", "owner": True}]}
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.safe_dump(data, f)
    with pytest.raises(ValueError, match="one owner"):
        load_company(session, f.name, FakeAI())


def test_owner_has_no_team_role(world):
    """The owner sits above every team: never a worker or supervisor in one."""
    world.enroll_all()
    client = _client()
    people = {p["name"]: p for p in client.get(_url(world), auth=AUTH).json()}
    owner, vikram = people["Anil Kapoor"], people["Vikram"]
    assert owner["roles"] == {}
    assert client.patch(_url(world, f"/{owner['id']}"), auth=AUTH,
                        json={"roles": {"QC": "worker"}}).status_code == 422

    # Handing ownership to a supervisor removes his team roles.
    assert vikram["roles"] == {"Toolroom": "supervisor"}
    made = client.patch(_url(world, f"/{vikram['id']}"), auth=AUTH, json={"is_owner": True}).json()
    assert made["is_owner"] and made["roles"] == {}


def test_add_owner_takes_no_roles(world):
    client = _client()
    old = next(p for p in client.get(_url(world), auth=AUTH).json() if p["is_owner"])
    world.person("Anil Kapoor").is_owner = False  # a company with no owner yet
    world.s.commit()
    assert client.post(_url(world), auth=AUTH, json={"name": "Neha Owner", "is_owner": True,
                                                     "roles": {"QC": "supervisor"}}).status_code == 422
    added = client.post(_url(world), auth=AUTH, json={"name": "Neha Owner", "is_owner": True}).json()
    assert added["is_owner"] and added["roles"] == {}


def test_page_has_a_separate_add_owner_form(world):
    page = _client().get(f"/admin/{world.company.id}", auth=AUTH).text
    assert 'id="add-owner"' in page and 'name="is_owner"' not in page


def test_delete_only_someone_without_history(world):
    client = _client()
    added = client.post(_url(world), auth=AUTH, json={"name": "Typo Name", "roles": {"QC": "worker"}}).json()
    client.post(_url(world, f"/{added['id']}/link"), auth=AUTH)
    assert client.delete(_url(world, f"/{added['id']}"), auth=AUTH).json() == {"deleted": added["id"]}
    assert "Typo Name" not in {p["name"] for p in client.get(_url(world), auth=AUTH).json()}

    world.enroll_all()
    world.script("job", intent="task_assignment", tasks=[{
        "title": "press setup", "assignee_name": "Mohan", "deadline_iso": world.tomorrow()}])
    world.dm("Deepak", "job")
    refused = client.delete(_url(world, f"/{world.person('Mohan').id}"), auth=AUTH)
    assert refused.status_code == 409 and "Deactivate" in refused.json()["detail"]
    assert client.delete(_url(world, f"/{world.person('Anil Kapoor').id}"), auth=AUTH).status_code == 409


def test_page_has_change_owner_and_delete(world):
    page = _client().get(f"/admin/{world.company.id}", auth=AUTH).text
    assert 'id="change-owner"' in page and "title: 'Delete'" in page and "form.add[hidden]{display:none}" in page
