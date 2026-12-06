"""Selection rules for the abroad gap-fill script (scripts/abroad/gapfill_select.py): pure, no network."""

from __future__ import annotations

from scripts.abroad.gapfill_select import (
    cover_problem, fields_to_fill, logo_candidates, logo_problem, name_tokens, pick_cover, review_medium,
    subject_problem, trademark_license, website_logo_image,
)


def match(label, description, reason="exact name", qid="Q1"):
    return {"qid": qid, "label": label, "description": description, "reason": reason}


def photo(file, width=4000, height=3000, **extra):
    return {"file": f"File:{file}", "width": width, "height": height, "mime": "image/jpeg",
            "license": "CC BY-SA 4.0", "credit": "Jane Doe", "sourceUrl": f"https://commons.wikimedia.org/wiki/File:{file}",
            **extra}


def ctx(name="Aston University", city="Birmingham", coords=None, campuses=()):
    return {"own": name_tokens(name), "city": city, "coords": coords, "campuses": list(campuses)}


# ---------------------------------------------------------------- medium matches
def test_medium_exact_name_with_irrelevant_namesake_is_accepted():
    ok, _ = review_medium("Clark University", "usa", match("Clark University", "private university in Worcester"),
                          "Worcester", {"label": "Clark University", "description": "power station with capacity >1MW"})
    assert ok


def test_medium_rejects_wrong_kind_of_item():
    for description in ("unincorporated community in Pennsylvania", "residential college at Yale University",
                        "public university system in California", "education organization in Sydney"):
        ok, _ = review_medium("Some University", "usa", match("Some University", description), None)
        assert not ok, description


def test_medium_rejects_true_namesake_institution():
    ok, reason = review_medium("University of St. Thomas", "usa",
                               match("University of St. Thomas", "private Catholic university in Saint Paul"),
                               "Saint Paul", {"label": "University of St. Thomas", "description": "university in Houston"})
    assert not ok and "same name" in reason


def test_medium_namesake_campus_is_not_a_conflict():
    ok, _ = review_medium("Webster University", "usa", match("Webster University", "university in Webster Groves"),
                          "St. Louis", {"label": "Webster University", "description": "education organization"})
    assert ok


def test_medium_rejects_other_campus_or_city():
    ok, reason = review_medium("University of Michigan – Flint", "usa",
                               match("University of Michigan", "public research university in Ann Arbor",
                                     "exact match on shortened name"), "Ann Arbor")
    assert not ok and "Flint" in reason
    ok, _ = review_medium("Hult International Business School Boston", "usa",
                          match("Hult International Business School", "business school", "exact match on shortened name"),
                          "Dubai")
    assert not ok
    ok, _ = review_medium("Texas A & M University – Kingsville", "usa",
                          match("Texas A&M University", "public research university in College Station, Texas",
                                "exact match on shortened name"), "College Station")
    assert not ok


def test_medium_accepts_city_country_and_school_suffixes():
    cases = [
        ("Miami University, Oxford", "Miami University", "Oxford"),
        ("University of the Sunshine Coast Australia", "University of the Sunshine Coast", None),
        ("Fordham University (Gabelli School of Business)", "Fordham University", "New York City"),
        ("University of Denver, Colorado (Daniel's College of Business)", "University of Denver", "Denver"),
        ("University of California Berkeley Extension", "University of California, Berkeley", "Berkeley"),
    ]
    for name, label, city in cases:
        country = "australia" if "Australia" in name else "usa"
        ok, reason = review_medium(name, country, match(label, "public research university", "exact match on shortened name"),
                                   city)
        assert ok, (name, reason)


def test_medium_close_name_only_for_spelling_variants():
    assert review_medium("St. Mary's University Twickenham", "uk",
                         match("St Mary's University, Twickenham", "university in Richmond upon Thames", "close name (0.95)"),
                         "London")[0]
    assert not review_medium("Johnson & Wales University", "usa",
                             match("Johnson & Wales University, Providence", "private university", "close name (0.95)"),
                             None)[0]


def test_medium_rejects_item_without_country():
    assert not review_medium("SAE University College", "australia",
                             match("SAE Institute", "private arts college", "exact name, no country on Wikidata"), None)[0]


# ---------------------------------------------------------------- covers
def test_cover_rejects_people_events_interiors_objects_sports():
    for file in ("Reggie Martin speaking at Aston University.jpg", "Aston University State Election Forum.jpg",
                 "Aston University library interior.jpg", "Aston University campus map.jpg",
                 "Aston University logo.png", "Statue at Aston University campus.jpg",
                 "Aston University stadium.jpg", "Aston University bus entrance.jpg",
                 "Aston University graduation ceremony.jpg"):
        assert cover_problem(photo(file), ctx()) is not None, file


def test_cover_rejects_small_portrait_and_unlicensed():
    assert "landscape" in cover_problem(photo("Aston University campus.jpg", 1000, 700), ctx())
    assert "landscape" in cover_problem(photo("Aston University campus.jpg", 3000, 4000), ctx())
    assert "attribution" in cover_problem(photo("Aston University campus.jpg", credit=None), ctx())
    assert cover_problem({**photo("Aston University campus.svg"), "mime": "image/svg+xml"}, ctx())


def test_cover_rejects_other_institution_and_satellite_campus():
    assert "another institution" in cover_problem(photo("Birmingham City University building.jpg"), ctx())
    griffith = ctx("Griffith University", "Mount Gravatt")
    assert "campus" in cover_problem(photo("Griffith University Nathan Campus.jpg"), griffith)
    multi = ctx("Western University", "Sydney", campuses=["Sydney", "Melbourne"])
    assert "Melbourne" in cover_problem(photo("Western University building, Melbourne.jpg"), multi)


def test_cover_own_name_variants_are_fine():
    assert cover_problem(photo("Aston University main building.jpg"), ctx()) is None
    hull = ctx("University of Hull", "Hull")
    assert cover_problem(photo("Hull University Business School building.jpg"), hull) is None


def test_cover_rejects_far_geotag_and_old_or_archival():
    near = ctx(coords=(52.486, -1.889))
    assert cover_problem(photo("Aston University campus.jpg", geo=(52.49, -1.89)), near) is None
    assert "km" in cover_problem(photo("Aston University campus.jpg", geo=(51.5, -0.12)), near)
    assert "old photo" in cover_problem(photo("Aston University campus.jpg", dateTaken="1972-05-01"), ctx())
    assert "archival" in cover_problem(photo("Aston University building 1925.jpg"), ctx())


def test_cover_needs_evidence_it_shows_the_campus():
    assert "nothing says" in cover_problem(photo("DSC_0042.jpg"), ctx())
    assert cover_problem(photo("DSC_0042.jpg", categories=["Buildings of Aston University"]), ctx()) is None


def test_pick_cover_prefers_exterior_and_reports_rejections():
    candidates = [
        photo("DSC_0042.jpg", categories=["Buildings of Aston University"]),
        photo("Aston University campus aerial view.jpg", 2400, 1400),
        photo("Reggie Martin speaking at Aston University.jpg"),
    ]
    best, rejected = pick_cover(candidates, ctx())
    assert best["file"] == "File:Aston University campus aerial view.jpg"
    assert any("speaking" in r["reason"] for r in rejected)
    assert pick_cover([photo("Reggie Martin speaking at Aston University.jpg")], ctx())[0] is None


def test_subject_problem_for_curated_covers():
    assert subject_problem({"file": "File:UofOsign.JPG"})  # run-together title
    assert subject_problem({"file": "File:University of Oregon sign.JPG"})
    assert subject_problem({"file": "File:Johnson Hall, University of Oregon.jpg"}) is None


# ---------------------------------------------------------------- logos
PAGE = """<html><head>
<link rel="icon" href="/favicon.ico">
<link rel="icon" type="image/png" sizes="32x32" href="/fav-32.png">
<link rel="icon" type="image/png" sizes="192x192" href="/fav-192.png">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-180.png">
<link rel="mask-icon" href="/safari.svg">
<meta property="og:logo" content="https://cdn.example.edu/og-logo.png">
</head><body><header class="site-header"><a href="/"><img class="brand-logo" src="/img/logo.png" alt="Example University"></a>
</header><img src="https://www.facebook.com/tr?id=1" alt="logo"></body></html>"""


def test_logo_candidates_order_and_filters():
    found = logo_candidates(PAGE, "https://www.example.edu/")
    urls = [c["url"] for c in found]
    assert urls[0] == "https://www.example.edu/apple-180.png"
    assert urls[1] == "https://www.example.edu/fav-192.png"
    assert "https://www.example.edu/img/logo.png" in urls
    assert urls[-1] == "https://cdn.example.edu/og-logo.png"
    assert not any("fav-32" in u or "favicon.ico" in u or "safari.svg" in u or "facebook" in u for u in urls)


def test_logo_candidates_fall_back_to_default_apple_touch_icon():
    found = logo_candidates("<html><head><title>x</title></head></html>", "https://uni.edu/home")
    assert [c["url"] for c in found] == ["https://uni.edu/apple-touch-icon.png"]


def test_logo_problem_sizes_shapes_and_generic():
    assert logo_problem(180, 180) is None
    assert logo_problem(600, 150) is None  # wide wordmark
    assert "too small" in logo_problem(64, 64)
    assert "too tall" in logo_problem(100, 300)
    assert "too wide" in logo_problem(1400, 100)
    assert "too small" in logo_problem(150, 30)
    assert "blank" in logo_problem(180, 180, colors=1)
    assert "generic" in logo_problem(180, 180, url="https://x.edu/wp-includes/images/w-logo-blue.png")


def test_website_logo_attribution():
    image = website_logo_image("Bond University", "https://bond.edu.au/a.png", "https://bond.edu.au/", 180, 180)
    assert image["source"] == "other"
    assert image["credit"] == "© Bond University"
    assert image["license"] == "Trademark of Bond University, shown for identification"
    assert image["sourceUrl"] == "https://bond.edu.au/"
    long = "University of California Riverside, Professional & Global Education (UCR PGE)"
    assert len(trademark_license(long)) <= 80


# ---------------------------------------------------------------- applying
def test_fields_to_fill_only_empty_and_not_admin_edited():
    patch = {"coverImage": {"url": "https://a"}, "logo": {"url": "https://b"}, "description": "Text",
             "descriptionSource": {"name": "Wikipedia"}, "website": "https://ignored", "logoFile": "x.png"}
    live = {"coverImage": None, "logo": {"url": "https://existing"}, "description": "", "adminEdited": []}
    assert fields_to_fill(live, patch) == {"coverImage": {"url": "https://a"}, "description": "Text",
                                           "descriptionSource": {"name": "Wikipedia"}}
    locked = {"coverImage": None, "logo": None, "description": None, "adminEdited": ["coverImage", "description"]}
    assert fields_to_fill(locked, patch) == {"logo": {"url": "https://b"}}
    assert fields_to_fill(None, patch) == {}
    assert fields_to_fill({"coverImage": {"url": ""}}, {"coverImage": {"url": "https://a"}}) == {
        "coverImage": {"url": "https://a"}}


# ---------------------------------------------------------------- other free sources
def openverse(**extra):
    return {"title": "Aston University main building", "license": "by-sa", "license_version": "2.0",
            "license_url": "https://creativecommons.org/licenses/by-sa/2.0/", "creator": "Jane Doe",
            "foreign_landing_url": "https://www.flickr.com/photos/jane/1", "url": "https://live.staticflickr.com/1.jpg",
            "provider": "flickr", "filetype": "jpg", "width": 3000, "height": 2000, "tags": [{"name": "campus"}],
            "thumbnail": "https://api.openverse.org/v1/images/x/thumb/", **extra}


def test_openverse_candidate_licences_and_attribution():
    from scripts.abroad.gapfill_select import openverse_candidate, stored_image

    candidate, _ = openverse_candidate(openverse())
    assert candidate["license"] == "CC BY-SA 2.0" and candidate["credit"] == "Jane Doe"
    image = stored_image(candidate)
    assert image["source"] == "other" and image["sourceUrl"] == "https://www.flickr.com/photos/jane/1"
    assert stored_image(openverse_candidate(openverse(provider="wikimedia"))[0])["source"] == "wikimedia"
    for bad in ("by-nc", "by-nd", "by-nc-sa", "", None):
        assert openverse_candidate(openverse(license=bad))[0] is None, bad
    assert openverse_candidate(openverse(creator=""))[0] is None
    assert openverse_candidate(openverse(license="cc0", creator=""))[0]["credit"].startswith("Unknown author")
    assert openverse_candidate(openverse(mature=True))[0] is None


def test_names_university_needs_the_full_name():
    from scripts.abroad.gapfill_select import names_university, openverse_candidate

    candidate, _ = openverse_candidate(openverse())
    assert names_university(candidate, ["Aston University"])
    assert not names_university(candidate, ["Aston Business School"])
    other, _ = openverse_candidate(openverse(title="Campus view", tags=[{"name": "aston university"}]))
    assert names_university(other, ["Aston University"])
    assert not names_university(openverse_candidate(openverse(title="Bostonuniversity"))[0], ["Boston University"])


def test_openverse_wikimedia_results_use_commons_thumbnails():
    from scripts.abroad.gapfill_select import openverse_candidate

    candidate, _ = openverse_candidate(openverse(
        provider="wikimedia", url="https://upload.wikimedia.org/wikipedia/commons/b/b0/Aston_University.JPG"))
    assert candidate["thumbUrl"] == ("https://upload.wikimedia.org/wikipedia/commons/thumb/b/b0/Aston_University.JPG/"
                                     "1920px-Aston_University.JPG")
    assert candidate["preview"].endswith("/330px-Aston_University.JPG")
    flickr, _ = openverse_candidate(openverse())
    assert flickr["thumbUrl"] == flickr["url"]
