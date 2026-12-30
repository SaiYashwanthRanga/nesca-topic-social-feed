from app.core import normalise_topics
from app.sources.mastodon import html_to_text


def test_topic_drops_recency_words():
    t = normalise_topics(["latest AI updates"])[0]
    assert (t.phrase, t.hashtag) == ("AI", "ai")


def test_camel_case_hashtag():
    t = normalise_topics(["#MachineLearning"])[0]
    assert (t.phrase, t.hashtag) == ("Machine Learning", "machinelearning")


def test_dedupes_and_caps():
    topics = normalise_topics(["AI", "#ai", "news about AI", "a", "b", "c", "d", "e", "f"])
    assert [t.hashtag for t in topics] == ["ai", "a", "b", "c", "d"]


def test_html_is_reduced_to_text():
    assert html_to_text('<p>Hi <a href="x">#AI</a></p><p><script>x</script>&amp; bye</p>') == "Hi #AI\nx& bye"
