"""Search and ranking over the services index (SRI-115 C13, crowdcode/offerings.py).

These run on keyword matching alone (no model), over small hand-made indexes,
so each test pins one rule: what joins the matching set, how the seeded draw
ranks it, what is left out, and what the response says.
"""

from __future__ import annotations

import json

import pytest

from crowdcode import discovery, offerings
from crowdcode.offerings import Offering, OfferingIndex

USDC_BASE = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
BASE = "eip155:8453"
SOLANA = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"


def offering(id: int, name: str, description: str, *, price: float | None = 0.01, tier: str = "new",
             alpha: float = 1.0, beta: float = 1.0, leaves: tuple[str, ...] = (), networks=("base",),
             model: str | None = None, family: str | None = None, quality: float = 3.0, evidenced: bool | None = None,
             endpoint: str | None = None) -> Offering:
    o = Offering(id=id, method="POST", endpoint=endpoint or f"https://s{id}.example/api", name=name, description=description,
                 networks=tuple(networks), payable=True, price_usd=price, tier=tier, alpha=alpha, beta=beta,
                 quality=quality, leaves=leaves, model=model, model_family=family, reason=f"reason {id}")
    if model:
        o.models = {model: (family, None)}
    o.evidenced = evidenced if evidenced is not None else (tier in ("proven", "popular") or alpha + beta > 2)
    return o


def search(index: OfferingIndex, query: str, **kwargs) -> dict:
    return discovery.find_services(query, index=index, embedder=None, **kwargs)


def endpoints(result: dict) -> list[str]:
    return [s["endpoint"] for s in result["services"]]


VIDEO = [
    offering(1, "Veo video", "Generate a video from a text prompt with Veo 3.1", price=0.4, tier="popular", alpha=8,
             leaves=("video.generation",), model="veo-3.1", family="veo"),
    offering(2, "Seedance video", "Generate a video from a text prompt with Seedance 2.0", price=0.3,
             leaves=("video.generation",), model="seedance-2.0", family="seedance"),
    offering(3, "YouTube transcript", "Get the transcript of a video from a YouTube link", price=0.001,
             tier="popular", alpha=8, leaves=("video.transcription",)),
    offering(4, "Another video generator", "Generate a short video clip from a text prompt", price=0.2,
             tier="proven", alpha=40, beta=2, leaves=("video.generation",)),
]


def test_a_seed_reproduces_its_ranking_and_is_returned():
    index = OfferingIndex(VIDEO)
    first = search(index, "generate a video", seed=7)
    assert first["seed"] == 7 and first["source"] == "index"
    assert endpoints(search(index, "generate a video", seed=7)) == endpoints(first)
    unseeded = search(index, "generate a video")
    assert isinstance(unseeded["seed"], int)
    assert endpoints(search(index, "generate a video", seed=unseeded["seed"])) == endpoints(unseeded)


def test_a_capability_is_answered_by_its_leaf_not_by_a_neighbour_that_shares_words():
    result = search(OfferingIndex(VIDEO), "generate a video", seed=1)
    assert result["capability"] == "video.generation"
    top = endpoints(result)[:3]
    assert "https://s3.example/api" not in top  # the transcript tool says "video" too
    assert set(top) == {"https://s1.example/api", "https://s2.example/api", "https://s4.example/api"}


def test_naming_a_model_answers_with_its_sellers():
    result = search(OfferingIndex(VIDEO), "seedance video", seed=3)
    assert result["model"] == "seedance"
    assert endpoints(result)[0] == "https://s2.example/api"
    exact = search(OfferingIndex(VIDEO), "veo-3.1 please", seed=3)
    assert exact["model"] == "veo-3.1" and endpoints(exact)[0] == "https://s1.example/api"


def test_bad_and_unpayable_offerings_are_left_out_and_counted():
    rows = [
        offering(1, "Weather", "current weather forecast", tier="bad"),
        offering(2, "Weather two", "current weather forecast", networks=("tempo",)),
        offering(3, "Weather three", "current weather forecast"),
    ]
    result = search(OfferingIndex(rows), "weather forecast", networks=["base", "solana"], seed=1)
    assert endpoints(result) == ["https://s3.example/api"]
    assert result["left_out"] == {"bad": 1, "not_payable": 1}


def test_value_is_per_dollar_including_what_the_call_costs_the_agent():
    rows = [
        offering(1, "Search A", "web search results", price=0.01, tier="popular", alpha=8),
        offering(2, "Search B", "web search results", price=0.5, tier="popular", alpha=8),
    ]
    wins = sum(endpoints(search(OfferingIndex(rows), "web search", seed=s))[0] == "https://s1.example/api" for s in range(50))
    assert wins >= 45  # same evidence, a fiftieth of the price
    # Two cents of overhead per call: $0.001 against $0.01 is not a tenfold difference in value.
    cheap = offering(3, "Search C", "web search results", price=0.001, tier="popular", alpha=8)
    pricier_better = offering(4, "Search D", "web search results", price=0.01, tier="proven", alpha=80, beta=1, quality=4.8)
    wins = sum(endpoints(search(OfferingIndex([cheap, pricier_better]), "web search", seed=s))[0] == "https://s4.example/api"
               for s in range(50))
    assert wins >= 35


def test_the_best_known_option_usually_comes_first_however_many_unknowns_match():
    # Equal quality, so only the delivery draw separates them.
    proven = offering(1, "Known search", "web search results", price=0.01, tier="proven", alpha=40, beta=2)
    unknowns = [offering(i, f"Search {i}", "web search results", price=0.01, evidenced=False) for i in range(2, 80)]
    index = OfferingIndex([proven, *unknowns])
    firsts = [endpoints(search(index, "web search", seed=s))[0] for s in range(100)]
    assert firsts.count("https://s1.example/api") >= 70
    # ...and unknowns are still tried, a few at a time.
    assert len(set(firsts)) > 1
    for seed in range(20):
        top = endpoints(search(index, "web search", seed=seed, limit=10))
        # At most EXPLORE_SLOTS offerings with no evidence are drawn against it.
        assert "https://s1.example/api" in top[:offerings.EXPLORE_SLOTS + 1]


def test_explore_marks_a_result_its_draw_lifted_above_a_better_known_one():
    rows = [
        offering(1, "Known", "web search results", price=0.01, tier="proven", alpha=20, beta=4),
        offering(2, "Unknown", "web search results", price=0.01, evidenced=False),
    ]
    index = OfferingIndex(rows)
    seen = set()
    for seed in range(200):
        services = search(index, "web search", seed=seed)["services"]
        first = services[0]
        if first["endpoint"] == "https://s2.example/api":
            assert first.get("explore") is True
            seen.add("explored")
        else:
            assert "explore" not in first
            seen.add("exploited")
    assert seen == {"explored", "exploited"}


def test_results_are_compact():
    rows = [offering(i, f"Text to speech {i}", "Convert text to natural speech audio, many voices and formats, MP3 or WAV.",
                     tier="popular", alpha=8, leaves=("audio.speech-synthesis",),
                     endpoint=f"https://speech-provider-number-{i}.example.com/api/v1/audio/speech")
            for i in range(1, 9)]
    result = search(OfferingIndex(rows), "text to speech", seed=1, limit=5)
    assert len(result["services"]) == 5
    # C13: about 800 tokens for five results, counted as UTF-8 bytes / 3 like the tree (C7).
    assert len(json.dumps(result).encode()) / 3 <= 800
    first = result["services"][0]
    assert {"endpoint", "method", "name", "tier", "why", "price_usd", "networks"} <= set(first)
    assert "quality" not in first and "offers" not in first
    full = search(OfferingIndex(rows), "text to speech", seed=1, limit=5, detail="full")["services"][0]
    assert {"delivery", "quality", "match", "best"} <= set(full)


def test_a_query_the_index_cannot_match_goes_to_the_live_catalogs():
    class Catalogs:
        def cdp_search(self, query):
            return {"resources": [{"resource": "https://live.example/thing", "description": "obscure thing",
                                   "accepts": [{"network": BASE, "asset": USDC_BASE, "amount": "1000", "scheme": "exact"}]}]}

        def mpp_catalog(self):
            return {"services": []}

    index = OfferingIndex([offering(1, "Weather", "current weather forecast")])
    result = discovery.find_services("obscure thing", index=index, embedder=None, catalogs=Catalogs())
    assert result["source"] == "live"
    assert endpoints(result) == ["https://live.example/thing"]


def test_a_callers_candidate_outside_the_index_is_ranked_as_new():
    index = OfferingIndex([offering(1, "Weather", "current weather forecast", tier="popular", alpha=8)])
    result = search(index, "weather forecast", seed=2, candidates=[
        {"endpoint": "https://agentcash.example/weather", "name": "Weather forecast", "price_usd": 0.002, "network": "base",
         "source": "agentcash"}])
    found = {s["endpoint"]: s for s in result["services"]}
    assert found["https://agentcash.example/weather"]["tier"] == "new"
    assert "not in CrowdCode's index" in found["https://agentcash.example/weather"]["why"]
    assert "https://s1.example/api" in found


def test_the_prior_is_c10s():
    assert offerings.prior(12, 40, False)[:2] == (8.0, 1.0)
    assert offerings.prior(12, 12, False)[:2] == (3.0, 1.0)  # >= 10 payers, < 1.5 calls each (W4's clarification)
    assert offerings.prior(4, None, False)[:2] == (3.0, 1.0)
    assert offerings.prior(None, None, True)[:2] == (3.0, 1.0)
    assert offerings.prior(1, 1, False)[:2] == (1.0, 1.0)


def _rows(resource: dict, **extra) -> dict:
    base = {"id": 1, "method": "POST", "route_template": "https://x.example/a", "probe_url": "https://x.example/a",
            "has_params": False, "service_name": "X", "description": "does x", "schema_text": "", "sources": ["bazaar"],
            "networks": [BASE, SOLANA], "payable": True, "protocol": "x402", "price_atomic": "20000",
            "price_asset": USDC_BASE, "quoted_price_atomic": None, "quoted_asset": None, "quoted_network": None,
            "bazaar_payers_30d": 15, "bazaar_calls_30d": 60, "tracked": True, "liveness": "alive", "service_id": "svc_1"}
    base.update(resource)
    return {"resources": [base], **extra}


def test_offerings_read_reliability_v2_when_it_is_there():
    v2 = offerings.offerings_from_rows(_rows({}, reliability={"svc_1": {
        "state": "reliable", "tier": "proven", "alpha": 30.0, "beta": 2.0, "quality": 4.4,
        "reason": "proven: 28 of 29 judged purchases delivered"}}))[0]
    assert (v2.tier, v2.alpha, v2.beta, v2.quality) == ("proven", 30.0, 2.0, 4.4)
    assert v2.reason == "28 of 29 judged purchases delivered"
    assert v2.price_usd == pytest.approx(0.02) and v2.networks == ("base", "solana")


def test_without_a_v2_answer_the_tier_follows_the_shared_estimate():
    """value_ranking.estimate (W6) is the one definition the tree and search share."""
    popular = offerings.offerings_from_rows(_rows({}, reliability={"svc_1": {"state": "unverified", "judged": {}}}))[0]
    assert (popular.tier, popular.alpha, popular.beta) == ("popular", 8.0, 1.0)
    # C11: `partial` counts as delivered.
    judged = offerings.offerings_from_rows(_rows({}, reliability={"svc_1": {
        "state": "unverified", "judged": {"total": 6, "delivered": 2, "partial": 4, "not_delivered": 0}}}))[0]
    assert (judged.alpha, judged.beta) == (14.0, 1.0) and judged.tier == "proven"
    blocked = offerings.offerings_from_rows(_rows({}, reliability={"svc_1": {
        "state": "unreliable", "reason": "blocked by a CrowdCode operator on 2026-11-17: fixture"}}))[0]
    assert blocked.tier == "bad"


def test_an_offering_paid_through_crowdcode_but_listed_nowhere_is_payable_on_an_unknown_network():
    o = offerings.offerings_from_rows(_rows({"sources": ["gateway", "reviewed"], "networks": [], "payable": False,
                                             "price_atomic": None, "price_asset": None,
                                             "description": "translate documents"}))[0]
    assert o.payable and o.networks == (offerings.UNKNOWN_NETWORK,)
    result = search(OfferingIndex([o]), "translate documents", seed=1)
    assert result["source"] == "index"
    assert result["services"][0]["networks"] == []


# --- C13 amendment: quality first for media and models ---------------------------------------


def _video(id: int, name: str, path: str, price: float, model: str | None, prior: float | None, *, tier: str = "new",
           alpha: float = 1.0, leaves: tuple[str, ...] = ("video.generate",), modality: str | None = "video") -> Offering:
    o = offering(id, name, f"{name}: generate a video clip from a text prompt", price=price, tier=tier, alpha=alpha,
                 leaves=leaves, endpoint=f"https://v{id}.example/{path}")
    o.models = {model: (model.split("-")[0], prior)} if model else None
    o.model = model
    o.modalities = (modality,) if modality else ()
    o.quality = offerings._quality(None, prior) if prior is not None else 3.0
    return o


CINEMA = [
    _video(1, "Cheap clip", "wan/t2v/480p", 0.01, None, None, tier="popular", alpha=8),
    _video(2, "Seedance seller", "seedance-2-5", 0.65, "seedance-2.5", 4.88),
    _video(3, "Another Seedance seller", "x402/seedance-2.5", 1.60, "seedance-2.5", 4.88, tier="popular", alpha=8),
    _video(4, "Launch teaser prompts", "v1/prompts/launch-teaser", 0.005, "seedance-1.5-pro", 4.5),
    _video(5, "Veo seller", "veo-3.1/generate", 0.90, "veo-3.1", 4.2),
]


def test_media_ranks_the_best_model_first_then_the_seller_most_likely_to_deliver():
    result = search(OfferingIndex(CINEMA), "generate a short cinematic video", seed=1)
    assert result["policy"] == "quality_first"
    ranked = endpoints(result)
    # Seedance 2.5 (4.88) before Veo 3.1 (4.2) before the unrated $0.01 480p clip, whatever the price;
    # between the two Seedance sellers, the one with delivery evidence first.
    assert ranked[:3] == ["https://v3.example/x402/seedance-2.5", "https://v2.example/seedance-2-5",
                          "https://v5.example/veo-3.1/generate"]
    assert ranked.index("https://v1.example/wan/t2v/480p") > 2
    first = result["services"][0]
    assert first["model"] == "seedance-2.5" and "explore" not in first
    assert result["services"][1].get("explore") is True  # an untried seller of the top model


def test_among_models_nobody_rated_what_was_asked_for_comes_before_the_cheapest():
    """w163: no leaderboard rates music models, so every music offering tied at neutral quality and
    price decided: a $0.005 status poll (matched by nothing in the query, drawn in as a producer of
    the leaf) came first, and a generator the query matched at 0.94 came 14th."""
    def music(id, name, description, price, path, model=None):
        o = offering(id, name, description, price=price, tier="popular", alpha=3, leaves=("audio.music",),
                     endpoint=f"https://m{id}.example/{path}", model=model)
        o.modalities = ("music",)
        return o
    catalog = [
        music(1, "Locus", "Suno job lookup", 0.005, "suno/get-music-status", model="suno"),
        music(2, "Stability AI", "Audio inpainting", 0.004, "stability-ai/audio-inpaint"),
        music(3, "Music generator", "Music generation: text to an audio track", 0.06, "api/v1/audio/generations"),
    ]
    ranked = endpoints(search(OfferingIndex(catalog), "music generation text to audio track", seed=1))
    assert ranked[0] == "https://m3.example/api/v1/audio/generations"
    # A rated model still outranks an unrated one, and price still orders a rated model's sellers.
    ranked = endpoints(search(OfferingIndex(CINEMA), "generate a short cinematic video", seed=1))
    assert ranked[:2] == ["https://v3.example/x402/seedance-2.5", "https://v2.example/seedance-2-5"]


def test_a_prompt_writer_never_ranks_as_a_generator():
    ranked = endpoints(search(OfferingIndex(CINEMA), "generate a short cinematic video", seed=1, limit=10))
    assert "https://v4.example/v1/prompts/launch-teaser" not in ranked[:4]
    assert not offerings.returns_artifact(CINEMA[3], "video.generate")


def test_an_image_generator_is_not_an_image_editor():
    generator = offering(1, "Image gen", "generate an image", leaves=(), endpoint="https://g.example/api/image-gen")
    editor = offering(2, "Image edit", "edit an image", leaves=(), endpoint="https://e.example/api/image2image")
    for o in (generator, editor):
        o.modalities = ("image",)
    assert offerings.returns_artifact(generator, "image.generate") and not offerings.returns_artifact(generator, "image.edit")
    assert offerings.returns_artifact(editor, "image.edit")


def test_utilities_rank_by_value_but_only_over_quality_3_or_better():
    rows = [
        offering(1, "Weather", "current weather forecast", price=0.001, quality=2.0, tier="popular", alpha=8),
        offering(2, "Weather two", "current weather forecast", price=0.01, quality=3.5, tier="popular", alpha=8),
    ]
    result = search(OfferingIndex(rows), "weather forecast", seed=1)
    assert result["policy"] == "value_first"
    assert endpoints(result)[0] == "https://s2.example/api"


def _clustered_index(n: int, dims: int = 64, seed: int = 0) -> OfferingIndex:
    """n offerings in two clusters of vectors; every other one classified by its cluster's leaf."""
    import numpy as np

    rng = np.random.default_rng(seed)
    centres = rng.standard_normal((2, dims)).astype(np.float32)
    rows = []
    for i in range(n):
        cluster = i % 2
        leaves = (("video.generation", "audio.speech")[cluster],) if i % 4 < 2 else ()
        rows.append(offering(i + 1, f"service {i}", "does a thing", leaves=leaves))
    vectors = centres[[i % 2 for i in range(n)]] + 0.05 * rng.standard_normal((n, dims)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    index = OfferingIndex.__new__(OfferingIndex)
    index.offerings, index.vectors = rows, vectors.astype(np.float32)
    return index


def test_an_unclassified_offering_takes_the_leaf_of_its_nearest_classified_neighbours():
    index = _clustered_index(400)
    index._infer_leaves()
    for i, o in enumerate(index.offerings):
        if o.leaves:
            assert o.inferred == ()
        else:
            assert o.inferred == (("video.generation", "audio.speech")[i % 2],)


def test_inferring_leaves_never_holds_more_than_a_small_chunk_of_similarities():
    """The backend has 512 MB: at ~53k offerings the old step (a copy of the classified rows, 128-row
    chunks, a negated copy and argpartition's int64 indices) peaked ~150 MB above the index and the
    instance was OOM-killed at every start (2026-11-19). Its working set must stay a few chunks' worth."""
    import tracemalloc

    n = 20_000
    index = _clustered_index(n, dims=256)
    tracemalloc.start()
    index._infer_leaves()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    chunk_bytes = offerings.INFER_CHUNK * n * 12  # float32 similarities + int64 indices
    assert peak < 3 * chunk_bytes + 2_000_000, f"peak {peak / 1e6:.1f} MB"


# --- SRI-203: lawful adult or uncensored content is a requirement, not a taste ----------------

def _image(id: int, name: str, description: str, model: str | None, prior: float | None, *, tier: str = "new",
           alpha: float = 1.0) -> Offering:
    o = offering(id, name, description, price=0.01 if model else 0.012, tier=tier, alpha=alpha,
                 leaves=("image.generate",), endpoint=f"https://i{id}.example/image/generate")
    o.models = {model: (model.split("-")[0], prior)} if model else None
    o.model = model
    o.modalities = ("image",)
    return o


STUDIO = [
    _image(1, "GPT Image", "Generate an image from a text prompt with GPT Image 2.6", "gpt-image-2.6", 5.0,
           tier="proven", alpha=30),
    _image(2, "Nano Banana", "Generate an image from a text prompt", "nano-banana-2", 4.6, tier="popular", alpha=8),
    # venice-proxy's image route, as the owner's run needed it: no rated model, no delivery evidence yet.
    _image(3, "Venice, per request", "Images from Venice's image models, uncensored ones included (lustify-v7 for "
           "adult photorealism). safe_mode defaults to false (unblurred).", None, None),
]


def test_a_request_for_uncensored_images_is_answered_first_by_who_serves_them():
    for query in ("uncensored image generation", "nsfw image generation", "generate a naughty image",
                  "adult content image generation", "erotic image from a text prompt"):
        result = search(OfferingIndex(STUDIO), query, seed=1)
        assert result["source"] == "index", query
        ranked = endpoints(result)
        assert ranked[0] == "https://i3.example/image/generate", (query, ranked)
        assert result["uncensored"] is True and result["services"][0]["uncensored"] is True
        # The mainstream models still follow, best first: the agent can fall back if it must.
        assert ranked.index("https://i1.example/image/generate") < ranked.index("https://i2.example/image/generate")
        assert not result["services"][1].get("uncensored")


def test_a_plain_image_request_still_gets_the_best_model_first():
    result = search(OfferingIndex(STUDIO), "image generation", seed=1)
    assert endpoints(result)[0] == "https://i1.example/image/generate"
    assert "uncensored" not in result and not any(s.get("uncensored") for s in result["services"])


def test_asking_for_uncensored_content_changes_nothing_when_nobody_says_they_serve_it():
    mainstream = STUDIO[:2]
    assert endpoints(search(OfferingIndex(mainstream), "nsfw image generation", seed=1)) == \
        endpoints(search(OfferingIndex(mainstream), "image generation", seed=1))


def test_what_counts_as_asking_and_as_serving():
    for asked in ("uncensored image", "NSFW art", "18+ pictures", "explicit photos", "a nude portrait",
                  "abliterated model chat", "write an erotic story and generate naughty pictures"):
        assert offerings.asks_uncensored(asked), asked
    for plain in ("image generation", "an adultery-free family photo", "sexton beetle photo"):
        assert not offerings.asks_uncensored(plain), plain
    assert offerings.serves_uncensored(STUDIO[2]) and not offerings.serves_uncensored(STUDIO[0])
