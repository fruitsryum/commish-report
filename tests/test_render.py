"""Seam: commish.render.markdown.render_weekly and commish.render.discord.chunk_markdown / headline_embed."""

from commish.render.discord import chunk_markdown, headline_embed
from commish.render.markdown import render_weekly
from tests.test_validate import correct_newsletter


def test_weekly_markdown_prints_score_lines_from_facts_not_from_the_model(facts):
    n = correct_newsletter(facts)
    n.matchups[0].recap = "A rout."  # the model's recap carries no score; the renderer must still print it
    md = render_weekly(n, facts)

    assert md.startswith("# Jesse routs Jason, Norman survives Dana")
    assert "**Jesse 142.56, Jason 98.10**" in md and "**Norman 101.00, Dana 99.50**" in md
    assert "A rout." in md and "## Week 1 in review" in md
    after_second_score = md.split("**Norman 101.00, Dana 99.50**", 1)[1].split("\n## ", 1)[0]
    assert "Game of the Week" in after_second_score
    assert "## Standings" in md and "1-0" in md
    assert "## Week 2 preview" in md and "Pick: Jesse" in md
    assert "-# Data: Sleeper as of" in md and "provisional" in md


def test_weekly_markdown_lists_injuries_awards_and_power_rankings_from_facts(facts):
    md = render_weekly(correct_newsletter(facts), facts)
    assert "**Puka Nacua** (Jesse): Out, Knee" in md
    assert "**Bench blunder**" in md and "25.00" in md
    assert "1. **Jesse**" in md and "4. **Jason**" in md


def test_chunks_respect_the_limit_and_keep_markdown_well_formed():
    paragraphs = []
    for i in range(40):
        if i % 8 == 0:
            paragraphs.append(f"## Section {i // 8}")
        paragraphs.append(f"**Manager {i}** did something notable in paragraph {i}. " + "Lorem ipsum dolor sit amet. " * 12)
    paragraphs.append("```\nscore table line one\nscore table line two\n```")
    paragraphs.append("Closing " + "word " * 900)  # a single oversize paragraph must be hard-wrapped
    md = "\n\n".join(paragraphs)

    chunks = chunk_markdown(md, limit=1900)

    assert len(chunks) > 1 and all(len(c) <= 1900 for c in chunks)
    assert all(c.count("**") % 2 == 0 for c in chunks), "a bold span was split across chunks"
    assert all(c.count("```") % 2 == 0 for c in chunks), "a code fence was split across chunks"
    assert not any(c.rstrip().splitlines()[-1].startswith("## ") for c in chunks), "a header was left dangling"
    assert "".join("".join(chunks).split()) == "".join(md.split())


def test_headline_embed_fits_discord_limits(facts):
    n = correct_newsletter(facts)
    n.lede = "L" * 5000
    embed = headline_embed(n, facts)
    assert embed["title"] == n.headline and len(embed["description"]) <= 4000
    assert embed["description"].startswith("LLLL")


def test_power_rankings_render_all_play_and_the_eye_test(facts):
    from tests.test_validate import correct_newsletter

    n = correct_newsletter(facts)
    md = render_weekly(n, facts.model_copy(update={"commissioner_note": "Jason's roster is better than his record."}))
    assert "3-0-0" in md, "the all-play record is printed beside each manager"
    assert "**Commissioner's eye test:** Jason's roster is better than his record." in md
    assert "**Commissioner's eye test:**" not in render_weekly(n, facts)


def test_each_power_ranking_says_whether_the_record_was_earned(facts):
    """Asked for 2026-11-25: the record beside all-play, and what the gap between them says. Week 1 by hand:
    scores Jesse 142.56, Norman 101.00, Dana 99.50, Jason 98.10, so all-play is Jesse 3-0, Norman 2-1, Dana 1-2,
    Jason 0-3. Norman won with the second-best score (1.000 - 0.667 = +0.333, lucky); Dana lost with the
    third-best (0.000 - 0.333 = -0.333, unlucky); Jesse and Jason got exactly what their scores deserved."""
    md = render_weekly(correct_newsletter(facts), facts)
    lines = {line.split("**")[1]: line for line in md.split("## Power rankings", 1)[1].splitlines() if line[:1].isdigit()}

    assert lines["Jesse"].startswith("1. **Jesse**, 1-0, all-play 3-0-0: earned it")
    assert ", 1-0, all-play 2-1-0: lucky" in lines["Norman"]
    assert ", 0-1, all-play 1-2-0: unlucky" in lines["Dana"]
    assert ", 0-1, all-play 0-3-0: earned it" in lines["Jason"]


def test_the_luck_verdict_thresholds():
    """Week 11 of a real league: four managers at +0.030, +0.081, -0.091 and -0.111 luck."""
    from commish.stats.rankings import luck_verdict

    assert [luck_verdict(x) for x in (0.030, 0.081, -0.091, -0.111)] == ["earned it", "a little lucky", "a little unlucky", "unlucky"]
    assert [luck_verdict(x) for x in (0.0, 0.049, -0.049)] == ["earned it"] * 3
    assert [luck_verdict(x) for x in (0.05, -0.05, 0.10, -0.10)] == ["a little lucky", "a little unlucky", "lucky", "unlucky"]


def test_the_last_place_line_renders_under_the_standings(facts):
    from commish.stats.models import LastPlaceFact
    from tests.test_validate import correct_newsletter

    lp = LastPlaceFact(title="Sacko watch", roster_id=2, record="0-1", points_for=98.1, next_roster_id=4,
                       points_behind_next=1.4, games_behind_next=0)
    md = render_weekly(correct_newsletter(facts), facts.model_copy(update={"last_place": lp}))
    assert "**Sacko watch:** Jason (0-1) sits last, 1.40 points behind Dana." in md


def test_notebook_preview_items_get_a_fact_line_built_in_code():
    """Q36: records, streaks, projection and absences are rendered from the fact sheet; the model adds the sentences."""
    from commish.render.markdown import render_notebook
    from commish.stats.facts import compute_day_facts
    from commish.writer.schema import NotebookIssue, NotebookItem
    from tests.conftest import make_matchup, make_player, make_stat
    from tests.test_facts_week import four_team_week_one

    league, users, rosters, matchups, players = four_team_week_one()
    players["wr2"] = make_player("wr2", "Puka Nacua", "WR", "LAR", injury_status="Out")
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    full = [make_stat(pid, 2, {"pts_ppr": pts}) for pid, pts in
            [("qb1", 20.0), ("rb1", 19.0), ("wr1", 21.0), ("qb3", 14.0), ("rb3", 16.0), ("wr5", 9.0), ("wr6", 5.0)]]
    day = compute_day_facts(league, users, rosters, players, week=2, edition="wed", transactions=[], trending=[],
                            matchups_by_week=matchups, projections=full, previous_injury_statuses={})
    n = NotebookIssue(headline="Jesse and Norman collide", storylines_for_next_issue=[], items=[
        NotebookItem(subhead="Jesse vs Norman", body="Jesse rides a one-game streak in without Puka Nacua.", roster_ids=[1, 3], matchup_id=1),
        NotebookItem(subhead="Jason vs Dana", body="Both are looking for a first win.", roster_ids=[2, 4], matchup_id=2),
        NotebookItem(subhead="Commish recap", body="Set your lineups.", roster_ids=[], matchup_id=None),
    ])
    md = render_notebook(n, day)
    assert ("## Jesse vs Norman\n-# Jesse (1-0, W1) vs Norman (1-0, W1). Projected: Jesse 60.00, Norman 44.00, Jesse by 16.00. "
            "Out: Puka Nacua (Jesse).\n\nJesse rides") in md
    assert "## Jason vs Dana\n-# Jason (0-1, L1) vs Dana (0-1, L1). No projection yet.\n\nBoth are" in md
    assert "## Commish recap\n\nSet your lineups." in md


def test_playoff_weeks_render_a_bracket_section_instead_of_standings_and_power_rankings():
    from commish.stats.facts import compute_week_facts
    from tests.conftest import make_state
    from tests.test_facts_week import four_team_week_one, playoff_bracket_rows, playoff_league

    from tests.conftest import make_matchup

    league, users, rosters, matchups, players = four_team_week_one()
    matchups[2] = [make_matchup(1, 1, ["qb1", "rb1", "wr1", "wr2"], {}), make_matchup(3, 1, ["qb3", "rb3", "wr5", "wr6"], {}),
                   make_matchup(2, 2, ["qb2", "rb2", "wr3", "wr4"], {}), make_matchup(4, 2, ["qb4", "rb4", "wr7", "wr8"], {})]
    facts = compute_week_facts(playoff_league(), users, rosters, matchups, [], players, [], [], week=1, next_week=2,
                               state=make_state(), winners_bracket=playoff_bracket_rows(), losers_bracket=[])
    md = render_weekly(correct_newsletter(facts), facts)
    assert "## Playoffs" in md and "## Standings" not in md and "## Power rankings" not in md
    assert "Playoffs, round 1 of 2. 4 teams in the title bracket." in md
    assert "**Semifinal:** Jesse 142.56, Jason 98.10." in md and "**Semifinal:** Norman 101.00, Dana 99.50." in md
    assert "Next week: Championship, Jesse vs Norman; Third place, Jason vs Dana." in md
    # Round 1 of 2: the season is not over until the final, so last place is not "finished" yet.
    # This fixture's playoffs start in week 1, so no regular-season game has been played: there is no last place
    # yet, and naming whoever sorts last at 0-0 would be a false sentence.
    assert "Last place watch" not in md
    noted = render_weekly(correct_newsletter(facts), facts.model_copy(update={"commissioner_note": "Norman is the team to beat."}))
    assert "**Commissioner's note:** Norman is the team to beat." in noted, "the eye test is not lost in playoff weeks"


def test_the_finale_leads_with_a_champion_banner_and_the_run():
    from tests.test_facts_week import finale_facts

    facts = finale_facts()
    n = correct_newsletter(facts)
    md = render_weekly(n, facts)
    assert "## \U0001F3C6 Champion" in md and md.index("## \U0001F3C6 Champion") < md.index("## Week 3 in review")
    assert "**Jesse** wins the 2026 Test League championship." in md
    assert "Semifinal (week 2): Jesse 142.56, Jason 98.10" in md and "Championship (week 3): Jesse 120.50, Norman 110.00" in md
    assert "Third place: Jason." in md
    embed = headline_embed(n, facts)
    assert embed["title"] == "\U0001F3C6 Jesse wins the 2026 Test League championship"
    assert embed["description"].startswith(f"**{n.headline.strip()}**")


def test_a_notebook_subhead_and_its_fact_line_stay_with_the_item_they_introduce():
    """A heading followed by a "-#" fact line was not recognised as a heading block, so a long notebook could end
    one Discord message on "## Jesse vs Norman" and its stats, with the item itself opening the next message."""
    items = []
    for n in range(1, 7):
        items.append(f"## Item {n}\n-# Fact line {n}: records, streaks and the projection.\n\n" + ("Body words here. " * 18).strip())
    md = "# Friday Notebook\n\n" + "\n\n".join(items) + "\n"
    chunks = chunk_markdown(md, 600)
    assert len(chunks) > 1
    for n in range(1, 7):
        holder = next(c for c in chunks if f"Fact line {n}:" in c)
        after = holder.split(f"Fact line {n}:", 1)[1]
        assert "Body words here." in after, f"item {n}'s heading was stranded from its body"


def test_an_oversized_code_block_splits_into_complete_code_blocks_with_every_row_kept_in_order():
    """The standings table is a code block. Split anywhere else, a message would open a fence and never close it,
    and Discord would render the rest of the issue as code."""
    rows = [f"{i:>2}  Manager{i:<3} 6-1  962.12  W4" for i in range(1, 11)]
    chunks = chunk_markdown("```\n" + "\n".join(rows) + "\n```", 120)

    assert len(chunks) > 1 and all(len(c) <= 120 for c in chunks)
    assert all(c.startswith("```\n") and c.endswith("\n```") for c in chunks)
    assert [line for c in chunks for line in c.split("\n")[1:-1]] == rows


def test_a_code_line_wider_than_a_message_is_wrapped_and_a_giant_word_is_cut():
    """At a 40-character limit the fences take 8, so a 70-character code line becomes 32 + 32 + 6.
    A 50-letter word with no space to break at becomes 32 + 18."""
    assert chunk_markdown("```\n" + "x" * 70 + "\n```", 40) == [
        "```\n" + "x" * 32 + "\n```", "```\n" + "x" * 32 + "\n```", "```\n" + "x" * 6 + "\n```"]
    assert chunk_markdown("Intro.\n\n" + "y" * 50, 32) == ["Intro.", "y" * 32, "y" * 18]


def test_the_embed_keeps_the_lede_and_drops_standings_rows_that_do_not_fit(facts):
    """Discord rejects an embed description over 4000 characters, which would lose the headline message."""
    n = correct_newsletter(facts)
    long_lede = ("Jesse beat Jason. " * 300).strip()  # 5399 characters
    assert headline_embed(n.model_copy(update={"lede": long_lede}), facts)["description"] == long_lede[:3997].rstrip() + "..."

    lede = "L" * 3920
    description = headline_embed(n.model_copy(update={"lede": lede}), facts)["description"]
    snapshot = description[len(lede) + 2:].split("\n")
    assert len(description) <= 4000 and description.startswith(lede + "\n\n**Standings**")
    assert 1 < len(snapshot) < 1 + len(facts.standings), "some rows fit, not all, and none is cut mid-line"
    assert all(line.endswith(" PF") for line in snapshot[1:])


def _race():
    from commish.stats.models import PlayoffRace, RaceOutcome, RaceRow

    def o(w, l, endings, made, points, missed):
        return RaceOutcome(wins=w, losses=l, endings=endings, made_it=made, on_points=points, missed=missed)

    rows = [
        RaceRow(roster_id=1, record="7-4", outcomes=[o(3, 0, 8, 8, 0, 0), o(2, 1, 8, 8, 0, 0), o(1, 2, 1000, 998, 2, 0),
                                                     o(0, 3, 100, 50, 46, 4)]),
        RaceRow(roster_id=2, record="5-6", outcomes=[o(3, 0, 100, 94, 6, 0), o(2, 1, 100, 27, 61, 12),
                                                     o(1, 2, 100, 0, 20, 80), o(0, 3, 100, 0, 0, 100)]),
        RaceRow(roster_id=3, record="3-8", outcomes=[o(3, 0, 100, 0, 14, 86), o(2, 1, 100, 0, 0, 100),
                                                     o(1, 2, 100, 0, 0, 100), o(0, 3, 100, 0, 0, 100)]),
    ]
    return PlayoffRace(weeks_left=3, games_left=15, endings=32768, spots=6, teams=10, rows=rows, clinched=[],
                       tiebreak_only=[4], eliminated=[])


def test_the_playoff_race_reads_one_line_per_team_still_in_doubt(facts):
    md = render_weekly(correct_newsletter(facts), facts.model_copy(update={"playoff_race": _race()}))
    block = md.split("## Playoff race", 1)[1].split("\n## ", 1)[0]

    assert block.splitlines()[1] == (
        "-# 3 weeks left, 6 of 10 make it. Every way the last 15 games can go, all 32,768 of them, each game a coin "
        "flip. \"On points\" means level on wins for the last spot, settled by points for.")
    assert "**Jesse (7-4):** 2-1 or better: in. 1-2: in >99%, on points <1%. 0-3: in 50%, on points 46%, out 4%." in block
    assert ("**Jason (5-6):** 3-0: in 94%, on points 6%. 2-1: in 27%, on points 61%, out 12%. "
            "1-2: on points 20%, out 80%. 0-3: out.") in block
    assert "**Norman (3-8):** only 3-0 keeps it alive: on points 14%, out 86%." in block
    assert block.rstrip().endswith("-# Safe unless it comes down to points: Dana.")
    assert md.index("## Standings") < md.index("## Playoff race") < md.index("## Power rankings")


def test_the_race_footer_names_the_settled_teams_and_a_sure_thing_reads_plainly(facts):
    from commish.stats.models import PlayoffRace, RaceOutcome, RaceRow

    sure = RaceRow(roster_id=2, record="2-2", outcomes=[RaceOutcome(wins=1, losses=0, endings=2, made_it=2, on_points=0, missed=0),
                                                        RaceOutcome(wins=0, losses=1, endings=2, made_it=0, on_points=0, missed=2)])
    race = PlayoffRace(weeks_left=1, games_left=2, endings=4, spots=2, teams=4, rows=[sure], clinched=[1],
                       tiebreak_only=[], eliminated=[4, 3])
    block = render_weekly(correct_newsletter(facts), facts.model_copy(update={"playoff_race": race})).split("## Playoff race", 1)[1]

    assert "-# 1 week left, 2 of 4 make it. Every way the last 2 games can go, all 4 of them," in block
    assert "**Jason (2-2):** only 1-0 gets in." in block
    assert "-# Clinched: Jesse. Eliminated: Dana, Norman." in block



def test_a_median_race_says_how_the_median_is_counted(facts):
    from commish.stats.models import PlayoffRace

    race = PlayoffRace(weeks_left=1, games_left=5, endings=1632, spots=6, teams=10, rows=[], clinched=[1],
                       tiebreak_only=[], eliminated=[], median=True)
    block = render_weekly(correct_newsletter(facts), facts.model_copy(update={"playoff_race": race})).split("## Playoff race", 1)[1]
    assert block.splitlines()[1] == (
        "-# 1 week left, 6 of 10 make it. Every way the last 5 games and the median can go, all 1,632 of them, with "
        "every order of each week's scores equally likely. \"On points\" means level on wins for the last spot, "
        "settled by points for.")

def test_no_race_block_without_a_race(facts):
    assert "## Playoff race" not in render_weekly(correct_newsletter(facts), facts)
