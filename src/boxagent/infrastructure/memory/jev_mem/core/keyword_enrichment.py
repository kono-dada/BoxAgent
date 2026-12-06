"""Lexical enrichment for English and Chinese memory and query text."""

import re
from collections import Counter
from collections.abc import Mapping

from .entity_extraction import cjk_content_segments, extract_entities, strip_turn_wrappers

_ASCII_WORD = re.compile(r"\b[a-zA-Z]+\b", re.ASCII)
_ENGLISH_TURN_NOISE = {
    "image", "caption", "search", "thanks", "thank", "wow", "yeah", "yep", "nope", "maybe",
    "please", "sorry", "hello", "hi", "hey", "bye", "goodbye", "okay", "ok", "oh", "ah",
    "hmm", "um", "uh", "sounds", "glad", "haha", "yours", "mine", "hers", "theirs",
    "yes", "no", "good", "great", "nice", "sure", "well", "awesome", "congrats", "welcome",
}
_ENGLISH_MONTH = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\b", re.IGNORECASE,
)
_CHINESE_DATE = re.compile(
    r"\d{4}年(?:\d{1,2}月(?:\d{1,2}日)?)?|\d{1,2}月(?:\d{1,2}日)?|"
    r"\d{1,2}日|上周|上个月|去年|昨天|今天|明天"
)


def _metadata_terms(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


class KeywordEnricher:
    """Extract lexical evidence before indexing content or querying."""

    def __init__(self) -> None:
        self.stop_words = _ENGLISH_TURN_NOISE | {
            'the', 'a', 'an', 'is', 'was', 'are', 'were', 'been', 'be', 'have', 'has', 'had',
            'do', 'does', 'did', 'will', 'would', 'could', 'should', 'may', 'might', 'must',
            'can', 'shall', 'to', 'of', 'in', 'for', 'on', 'with', 'at', 'by', 'from', 'as',
            'but', 'or', 'and', 'if', 'so', 'yet', 'it', 'this', 'that', 'these', 'those',
            'i', 'you', 'he', 'she', 'we', 'they', 'me', 'him', 'her', 'us', 'them',
            'my', 'your', 'his', 'its', 'our', 'their', 'what', 'which', 'who',
            'when', 'where', 'why', 'how', 'all', 'each', 'every', 'both', 'few', 'more',
            'most', 'other', 'some', 'such', 'no', 'nor', 'not', 'only', 'own', 'same',
            'than', 'too', 'very', 'just', 'about', 'into', 'through', 'during', 'before',
            'after', 'above', 'below', 'between', 'under', 'again', 'further', 'then', 'once'
        }

    def extract_keywords(self, text: str, max_keywords: int = 15) -> list[str]:
        if max_keywords <= 0:
            return []
        names = extract_entities(text, max_entities=5)
        text = strip_turn_wrappers(text)
        dates = [
            *re.findall(r"\b(?:19|20)\d{2}\b", text)[:2],
            *_ENGLISH_MONTH.findall(text)[:2],
            *re.findall(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", text)[:2],
            *re.findall(r"\b\d{1,2}:\d{2}(?:\s*[apAP][mM])?\b", text)[:2],
            *_CHINESE_DATE.findall(text)[:3],
        ]
        words = Counter(
            word for word in _ASCII_WORD.findall(text.lower())
            if len(word) > 2 and word not in self.stop_words
        )
        chinese = Counter(cjk_content_segments(text))
        bigrams = self._bigrams(text, 5)
        preferred = [*names, *dates, *(term for term, _ in chinese.most_common(4))]
        if chinese:
            preferred.extend(term for term in bigrams if "_" not in term)
        terms = [
            *preferred,
            *(word for word, _ in words.most_common(20)),
            *bigrams[:3],
        ]
        return list(dict.fromkeys(term.casefold() for term in terms))[:max_keywords]

    def _bigrams(self, clean: str, top_n: int) -> list[str]:
        if top_n <= 0:
            return []
        words = _ASCII_WORD.findall(clean.lower())
        english = Counter(
            f"{left}_{right}" for left, right in zip(words, words[1:], strict=False)
            if len(left) > 2 and len(right) > 2
            and left not in self.stop_words and right not in self.stop_words
        )
        chinese = Counter(
            term[i:i + 2] for term in cjk_content_segments(clean)
            for i in range(len(term) - 1)
        )
        if not english or not chinese or top_n == 1:
            return [word for word, _ in (chinese + english).most_common(top_n)]
        chinese_terms = chinese.most_common(max(top_n // 2, top_n - len(english)))
        english_terms = english.most_common(top_n - len(chinese_terms))
        return [word for word, _ in (*english_terms, *chinese_terms)]

    def extract_bigrams(self, text: str, top_n: int = 5) -> list[str]:
        return self._bigrams(strip_turn_wrappers(text), top_n)

    def enrich_content(self, content: str, metadata: Mapping[str, object] | None = None) -> str:
        if not content:
            return content

        keywords = self.extract_keywords(content)
        if metadata:
            entities = _metadata_terms(metadata.get("entities"))[:5]
            facts = _metadata_terms(metadata.get("semantic_facts"))[:3]
            speaker = metadata.get("speaker")
            topic = metadata.get("topic")
            if isinstance(topic, str):
                entities.extend(word for word in topic.split() if len(word) > 2)
            if isinstance(speaker, str) and speaker:
                entities.append(speaker)
            for fact in facts:
                entities.extend(fact.split()[:2])
            keywords.extend(
                value for term in entities if (value := term.casefold()) not in self.stop_words
            )

        terms = list(dict.fromkeys(keywords))[:15]
        return f"{content} [KEYWORDS: {' '.join(terms)}]" if terms else content

    def enrich_query(self, query: str) -> str:
        keywords = self.extract_keywords(query, max_keywords=10)
        return f"{query} {' '.join(keywords[:8])}" if keywords else query


def test_enrichment() -> None:
    """Test the keyword enrichment functionality."""
    enricher = KeywordEnricher()

    print("="*60)
    print("Testing Keyword Enrichment")
    print("="*60)

    # Test content enrichment
    test_content = """
    Caroline mentioned that she's been researching adoption agencies
    because she and her husband are considering adoption. The process
    started in January 2023 and they visited three agencies in Boston.
    """

    print("\n1. Content Enrichment Test:")
    print("-" * 40)
    print("Original content:")
    print(test_content.strip())

    enriched = enricher.enrich_content(test_content)
    print("\nEnriched content:")
    print(enriched)

    # Extract just keywords
    keywords = enricher.extract_keywords(test_content)
    print(f"\nExtracted keywords: {keywords}")

    # Test with metadata
    test_metadata = {
        'speaker': 'Caroline',
        'entities': ['Caroline', 'Boston', 'adoption agencies'],
        'topic': 'adoption research',
        'semantic_facts': ['researching adoption', 'visiting agencies']
    }

    enriched_with_meta = enricher.enrich_content(test_content, test_metadata)
    print("\nEnriched with metadata:")
    print(enriched_with_meta)

    # Test query enrichment
    print("\n2. Query Enrichment Test:")
    print("-" * 40)

    test_queries = [
        "What did Caroline research about adoption?",
        "When did the charity race happen in October?",
        "Who is Melanie's best friend?",
        "How long did Jon stay in Boston?",
        "Where did they move from in 2023?"
    ]

    for query in test_queries:
        enriched_query = enricher.enrich_query(query)
        print(f"\nOriginal: {query}")
        print(f"Enriched: {enriched_query}")
        keywords = enricher.extract_keywords(query)
        print(f"Keywords: {keywords}")

if __name__ == "__main__":
    test_enrichment()
