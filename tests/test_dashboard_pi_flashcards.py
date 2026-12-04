"""The Pi dashboard's Flashcards card (bridge/pi_apps.py, bridge/templates/pi/flashcards.html): auth and CSRF, the
deck tree, selecting and clearing from the phone, sync with picks made elsewhere, and escaping of deck names
(which are the owner's words, never trusted markup). Deck names here are made up.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import re

import pytest

from bridge import pi_apps
from tests.test_dashboard_pi import (  # noqa: F401  (fixtures)
    AUTH, Page, bridge_app, client, dash, env, hermes, stack, tc,
)

st = pi_apps.st
PANEL = "/ui/pi/apps/flashcards"
DECKS = [{"name": "Garden", "due": 5}, {"name": "Garden::Herbs", "due": 3}, {"name": "Garden::Herbs::Basil", "due": 0},
         {"name": "Garden::Roses", "due": 2}, {"name": "Chess", "due": 40}, {"name": "std\\:\\:array", "due": 1}]


class Clock:
    now = 3_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def study(env, clock, monkeypatch):
    s = st.AnkiStudy(env / "state" / "anki-study.json", clock)
    monkeypatch.setattr(pi_apps, "study", s)
    return s


@pytest.fixture
def page(client, study):
    return Page(client)


def stored(env) -> dict:
    return json.loads((env / "state" / "anki-study.json").read_text())


# --- auth and CSRF ---------------------------------------------------------------------------------------
def test_the_card_and_its_actions_need_the_login(env, study):
    anonymous = tc()
    assert anonymous.get(PANEL).status_code == 401
    assert anonymous.post(f"{PANEL}/select", data={"deck": "x"}).status_code in (401, 403)
    assert anonymous.post(f"{PANEL}/clear").status_code in (401, 403)
    assert tc((AUTH[0], "wrong password!!")).get(PANEL).status_code == 401


def test_every_action_needs_the_csrf_token_and_a_refused_one_changes_nothing(client, page, study, env):
    study.update_decks(DECKS)
    for action in ("select", "clear"):
        assert client.post(f"{PANEL}/{action}", data={"deck": "Chess"}).status_code == 403
        assert client.post(f"{PANEL}/{action}", data={"deck": "Chess"}, headers={"X-CSRF-Token": "forged"}).status_code == 403
    assert stored(env)["selected_deck"] is None
    assert page.post(f"{PANEL}/select", deck="Chess").status_code == 200


# --- the page ----------------------------------------------------------------------------------------------
def test_the_apps_tab_holds_the_flashcards_card_after_the_timer(page):
    apps = page.html[page.html.index('id="panel-apps"'):page.html.index('id="panel-memory"')]
    assert apps.index('id="app-focus-timer"') < apps.index('id="app-flashcards"')
    assert 'hx-get="/ui/pi/apps/flashcards" hx-trigger="load"' in apps
    style = page.html[page.html.index("<style>"):page.html.index("</style>")]
    assert ".fc-pick" in style and "min-height: 2.75rem" in style and ".sr-only" in style
    assert "fc-search" in page.html and "data-age-s" in page.html     # the filter and the age ticker


def test_the_template_has_no_fixed_wide_widths():
    src = (bridge_app.Path(bridge_app.__file__).parent / "bridge" / "templates" / "pi" / "flashcards.html").read_text()
    assert not re.search(r"\bw-(?:[5-9]\d|\d{3,})\b", src) and "|safe" not in src      # deck names are never trusted markup


# --- the panel ---------------------------------------------------------------------------------------------------
def test_with_no_snapshot_it_says_where_decks_come_from(client, study):
    r = client.get(PANEL)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert 'data-field="empty"' in r.text and "No deck list yet" in r.text and "fc-search" not in r.text
    assert "No study deck picked" in r.text and "let&rsquo;s review my flashcards" in r.text
    assert 'hx-get="/ui/pi/apps/flashcards?rev=0&at=0"' in r.text


def test_the_snapshot_is_a_collapsible_tree_with_due_counts_and_an_age(client, study, clock):
    study.update_decks(DECKS)
    clock.now += 125
    html = client.get(PANEL).text
    assert html.count('class="fc-pick"') == len(DECKS)
    assert html.count("<details") == 2 and 'data-key="garden::herbs::basil"' in html      # Garden and Herbs have children
    assert "<details class=\"fc-group\" open" not in html                                   # nothing picked: all collapsed
    assert re.search(r'<span class="fc-name">Chess</span>\s*<span class="fc-due">40<span class="sr-only"> due</span>', html)
    assert 'fc-due fc-due-0">0' in html                                                     # empty decks are muted
    assert '<span class="fc-name">std::array</span>' in html                               # shown as the owner reads it
    assert "6 decks, due counts from <span data-age>2 min ago</span>" in html and 'data-age-s="125"' in html


def test_the_deck_to_pick_travels_as_json_in_hx_vals(client, study):
    study.update_decks([{"name": 'Odd "name" <b>&\' x', "due": 1}])
    html = client.get(PANEL).text
    vals = re.search(r"hx-vals='([^']*)'", html).group(1)
    assert json.loads(vals.replace("&#34;", '"')) == {"deck": 'Odd "name" <b>&\' x'}
    assert "<b>" not in html


@pytest.mark.parametrize("age,text", [(5, "just now"), (59, "just now"), (60, "1 min ago"), (3599, "59 min ago"), (3600, "1 h ago"),
                                      (86399, "23 h ago"), (86400 * 3, "3 days ago")])
def test_the_age_reads_like_a_person_would(client, study, clock, age, text):
    study.update_decks(DECKS)
    clock.now += age
    assert f"<span data-age>{text}</span>" in client.get(PANEL).text


def test_an_old_snapshot_says_so(client, study, clock):
    study.update_decks(DECKS)
    assert "That is old" not in client.get(PANEL).text
    clock.now += pi_apps.STALE_SNAPSHOT_S + 1
    assert "That is old" in client.get(PANEL).text


# --- selecting and clearing ----------------------------------------------------------------------------------------------
def test_picking_a_deck_from_the_phone(page, study, env):
    study.update_decks(DECKS)
    r = page.post(f"{PANEL}/select", deck="Garden::Herbs::Basil")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert (stored(env)["selected_deck"], stored(env)["selected_by"]) == ("Garden::Herbs::Basil", "phone")
    assert 'data-field="selected"' in r.text and '<p class="fc-leaf">Basil</p>' in r.text and '<p class="fc-parents">Garden / Herbs</p>' in r.text
    assert "0 due &middot; picked from the phone" in r.text and "Study deck set" in r.text
    assert 'aria-pressed="true"' in r.text and r.text.count('aria-pressed="true"') == 1
    assert "<details class=\"fc-group\" open>" in r.text and r.text.count("<details class=\"fc-group\" open>") == 2   # the path to it is open
    assert ">Clear<" in r.text
    assert 'hx-get="/ui/pi/apps/flashcards?rev=2&at=' in r.text


def test_a_pick_shows_where_it_came_from(client, study):
    study.update_decks(DECKS)
    study.select("Chess", "voice")
    assert "40 due &middot; picked by voice" in client.get(PANEL).text
    study.select("Garden", "robot")
    assert "5 due &middot; picked on the robot" in client.get(PANEL).text
    study.select("Garden::Roses", "")
    assert "2 due" in client.get(PANEL).text and "picked" not in client.get(PANEL).text


def test_clearing_goes_back_to_no_study_deck(page, study, env):
    study.update_decks(DECKS)
    study.select("Chess", "robot")
    r = page.post(f"{PANEL}/clear")
    assert r.status_code == 200 and stored(env)["selected_deck"] is None
    assert "No study deck picked" in r.text and "Study deck set" not in r.text and "fc-leaf" not in r.text


@pytest.mark.parametrize("data,why", [({"deck": "Not a deck"}, "list may have changed"), ({"deck": ""}, "use that deck name"),
                                      ({}, "use that deck name"), ({"deck": "x" * 500}, "use that deck name")])
def test_a_refused_pick_shows_a_message_and_changes_nothing(page, study, env, data, why):
    study.update_decks(DECKS)
    study.select("Chess")
    r = page.post(f"{PANEL}/select", **data)
    assert r.status_code == 200 and 'data-field="error"' in r.text and why in r.text
    assert stored(env)["selected_deck"] == "Chess" and "Chess" in r.text


def test_a_storage_failure_is_a_message_not_a_crash(page, study, monkeypatch):
    study.update_decks(DECKS)
    monkeypatch.setattr(study, "_save", lambda rec: (_ for _ in ()).throw(st.StudyError("storage", "I couldn't save the flashcard settings.")))
    r = page.post(f"{PANEL}/select", deck="Chess")
    assert r.status_code == 200 and "couldn&#39;t save" in r.text


def test_a_pick_whose_deck_vanished_says_so_and_can_be_cleared(client, study):
    study.update_decks(DECKS)
    study.select("Chess")
    study.update_decks([{"name": "Garden", "due": 1}])
    html = client.get(PANEL).text
    assert "Not in your Anki any more" in html and "Study deck set" in html and 'aria-pressed="true"' not in html


# --- staying in step with the robot and voice ---------------------------------------------------------------------------------
def test_the_poll_is_204_until_something_changes_elsewhere(client, study):
    study.update_decks(DECKS)
    rev = study.status()["rev"]
    at = int(study.status()["decks_updated_at"])
    assert client.get(PANEL, params={"rev": rev, "at": at}).status_code == 204
    assert client.get(PANEL, params={"rev": rev - 1}).status_code == 200
    study.select("Chess", "robot")                                     # the robot's Settings page
    r = client.get(PANEL, params={"rev": rev})
    assert r.status_code == 200 and "Chess" in r.text and f"?rev={rev + 1}" in r.text
    study.update_decks(DECKS)                                          # a refresh that found the same decks: still 204
    assert client.get(PANEL, params={"rev": rev + 1, "at": at}).status_code == 204


def test_a_refresh_that_found_the_same_decks_still_updates_the_shown_age(client, study, clock):
    study.update_decks(DECKS)
    first = study.status()
    page = client.get(PANEL).text
    assert f"&at={int(first['decks_updated_at'])}" in page
    clock.now += 3 * 3600
    assert client.get(PANEL, params={"rev": first["rev"], "at": int(first["decks_updated_at"])}).status_code == 204   # nothing refreshed yet
    study.update_decks(DECKS)                                          # the 30 minute refresh: same decks, rev unchanged
    now = study.status()
    assert now["rev"] == first["rev"]
    r = client.get(PANEL, params={"rev": first["rev"], "at": int(first["decks_updated_at"])})
    assert r.status_code == 200 and "just now" in r.text and "That is old" not in r.text and "h ago" not in r.text
    assert client.get(PANEL, params={"rev": now["rev"], "at": int(now["decks_updated_at"])}).status_code == 204


def test_decks_with_no_snapshot_time_render_instead_of_failing(client, study, env):
    import json as _json
    study.path.parent.mkdir(parents=True, exist_ok=True)
    study.path.write_text(_json.dumps({"rev": 1, "decks": DECKS, "decks_updated_at": 0}), encoding="utf-8")
    r = client.get(PANEL)
    assert r.status_code == 200 and "unknown time ago" in r.text and "Garden" in r.text


# --- the tree builder ------------------------------------------------------------------------------------------------------
def test_deck_tree_nests_by_double_colon_and_marks_the_path_to_the_pick():
    tree = pi_apps.deck_tree(DECKS, "Garden::Herbs::Basil")
    assert [n["label"] for n in tree] == ["Garden", "Chess", "std::array"]
    garden = tree[0]
    assert [c["label"] for c in garden["children"]] == ["Herbs", "Roses"] and garden["open"] and not garden["selected"]
    herbs = garden["children"][0]
    assert herbs["open"] and herbs["children"][0]["selected"] and herbs["children"][0]["due"] == 0
    assert not tree[1]["open"] and tree[2]["name"] == "std\\:\\:array" and tree[2]["label"] == "std::array"


def test_deck_tree_invents_unpickable_parents_and_survives_odd_order():
    tree = pi_apps.deck_tree([{"name": "A::B::C", "due": 2}, {"name": "A", "due": 7}, {"name": "::x", "due": 1}], None)
    a = tree[0]
    assert a["name"] == "A" and a["due"] == 7 and a["children"][0]["name"] is None and a["children"][0]["children"][0]["due"] == 2
    assert tree[1]["label"] == "(unnamed)" and tree[1]["children"][0]["label"] == "x"
    assert pi_apps.deck_tree([], "x") == []
    assert pi_apps.deck_tree([{"name": "A", "due": 1}], "Other")[0]["selected"] is False


def test_unpickable_parent_rows_render_without_a_button(client, study):
    study.update_decks([{"name": "Top::Leaf", "due": 2}])
    html = client.get(PANEL).text
    assert html.count('class="fc-pick"') == 1 and 'fc-name fc-plain">Top<' in html


def test_the_module_default_path_is_the_shared_state_file(monkeypatch):
    assert str(pi_apps.st.AnkiStudy("/data/state/anki-study.json").path) == "/data/state/anki-study.json"


def test_compose_gives_the_xiaozhi_and_dashboard_containers_the_hosts_state_file():
    root = bridge_app.Path(bridge_app.__file__).parent
    compose = (root / "deploy" / "pi" / "compose.yml").read_text()
    assert compose.count("STACKCHAN_ANKI_STUDY_FILE=/data/state/anki-study.json") == 2
    assert compose.count("- ./data/state:/data/state") == 2
    host = (root / "hermes-profile" / "mcp" / "anki.yaml").read_text()
    assert "STACKCHAN_ANKI_STUDY_FILE: ${userHome}/stackchan-repo/deploy/pi/data/state/anki-study.json" in host
    assert "COPY hermes-mcp/apps ./hermes-mcp/apps" in (root / "deploy" / "pi" / "Dockerfile.dashboard").read_text()
