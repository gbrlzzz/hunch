"""Freshness detector: does this prompt depend on current or external information?

Zero LLM, zero network, pure regex scoring so it runs in milliseconds on every prompt.
Covers English and Portuguese. Programming questions are NOT excluded: questions about APIs,
libraries, versions, known bugs, docs and current tools score like any other external question.
Only purely local work (this file, this branch, this ticket) gets a penalty.
"""
import re

_F = re.IGNORECASE

# (name, weight, pattern)
SIGNALS = [
    # Explicit request to research or look something up.
    ("explicit_research", 3, re.compile(
        r"\b(pesquis\w*|research(?:ing)?|look (?:it |this )?up|search (?:the web|online|for)|"
        r"procur[ae]r? (?:sobre|na internet|na web|online)|busca[r]? (?:sobre|na internet|na web|online)|"
        r"find out|google (?:it|this))\b", _F)),
    # Asking for evidence or sources (weak alone: "which sources did you use" is about the answer, not the world).
    ("evidence_words", 1, re.compile(r"\b(evid[eê]ncias?|relatos?|fontes confi[aá]veis|reliable sources|v[ií]deos? confi[aá]veis)\b", _F)),
    # The user says the knowledge is outdated.
    ("outdated_claim", 3, re.compile(r"\b(desatualizad\w*|destaualizad\w*|outdated|out of date|isso mudou|that changed|n[aã]o [eé] mais assim)\b", _F)),
    # Direct "which is the best" questions.
    ("best_question", 3, re.compile(r"\b(qual (?:o |a )?melhor|quais (?:os |as )?melhores|o melhor caminho|the best path|which is the best|what(?:'s| is) the best|v[aá]rias op[cç][oõ]es|several options)\b", _F)),
    # Recency, freshness, possibly outdated knowledge.
    ("recency", 2, re.compile(
        r"\b(hoje em dia|atualmente|ultimamente|recente(?:s|mente)?|desatualizad\w*|outdated|"
        r"nowadays|these days|currently|lately|latest|recently|up to date|this year|"
        r"este ano|esse ano|ainda (?:funciona|existe|vale|[eé] poss[ií]vel)|still (?:works?|exists?|supported)|"
        r"em 20[2-3]\d|in 20[2-3]\d|20[2-3]\d)\b", _F)),
    # What other people do / communities / market.
    ("others_practice", 3, re.compile(
        r"\b(como (?:as pessoas|a galera|o pessoal|os devs|todo mundo|as empresas|outros)|"
        r"o que (?:as pessoas|a galera|o pessoal)|how (?:do|are|did) (?:people|others|teams|devs|companies)|"
        r"what (?:do|are) people|anyone (?:else|using|tried)|algu[eé]m (?:j[aá]|usa|fez|conseguiu)|"
        r"comunidade|community|reddit|f[oó]runs?|forums?|mercado|market|concorrent\w*|competitors?|"
        r"nicho|demanda|demand|j[aá] (?:tinham|existe|criaram)|already exists?|someone already)\b", _F)),
    # Comparison, best option, recommendation, worth it.
    ("comparison", 2, re.compile(
        r"\b(melhor(?:es)? (?:forma|jeito|caminho|editor|ferramenta|op[cç][aãõ]\w*|alternativa\w*|"
        r"solu[cç][aã]o|modelo|model|app|lib|biblioteca|maneira|pr[aá]tica|servi[cç]o|plataforma)|"
        r"best (?:way|tool|option|practice|library|approach|alternative|service|platform|editor|model)|"
        r"alternativ\w+|\bvs\.?\b|versus|compar\w*|vale a pena|worth it|is it worth|should i use|"
        r"recomend\w*|recommend\w*|which (?:one|is better))\b", _F)),
    # External software and platform facts (programming included).
    ("external_software", 2, re.compile(
        r"\b(api|apis|sdk|mcp|plugin|extens[aãõ]\w*|extension|biblioteca|library|framework|"
        r"vers[aãõ]\w*|version|release|changelog|deprecated|depreciad\w*|breaking change|"
        r"bug conhecido|known (?:bug|issue)|issue no github|github issue|documenta[cç][aã]o|docs|"
        r"suporta|supports?|compat[ií]vel|compatible|rate limit|limite de|quota|cota)\b", _F)),
    # Prices, plans, policies, legal and platform rules.
    ("rules_and_prices", 2, re.compile(
        r"\b(pre[cç]os?|pricing|price|planos?|plans?|assinatura|subscription|quanto custa|how much|"
        r"termos?|terms|pol[ií]tica|policy|policies|permitid\w*|allowed|proibid\w*|forbidden|"
        r"banid\w*|banned|suspens\w*|suspended|denunci\w*|report(?:ed)?|legal|ilegal|licen[cç]a|license|"
        r"copyright|direitos autorais|lgpd|gdpr|privacidade|privacy)\b", _F)),
    # Capability questions about third-party tools ("can I ... in <tool>?").
    ("capability_question", 1, re.compile(
        r"\b(tem como|d[aá] pra|consigo|[eé] poss[ií]vel|is it possible|can i|can you|does it|onde (?:eu )?(?:aperto|clico|fica))\b", _F)),
]

# Purely local work: this repository, this branch, this ticket, these files.
LOCAL = re.compile(
    r"((?:^|[\s/'\"`])[\w\-]+\.(?:py|java|tsx?|md|json|xml|sql|jsp|kt|swift|go|rs|rb|php|yml|yaml|toml)\b|"
    r"[\w\-]+/[\w\-./]+\.jsx?\b|/Users/|~/|\bbranch\b|\bmerge\b|\bmr\b|"
    r"\bcommit\b|\bworktree\b|\bjira\b|atlassian\.net|\bestado\.md\b|"
    r"\b(?:esse|este|nesse|neste|desse|deste|this|that) (?:arquivo|file|c[oó]digo|code|m[eé]todo|method|"
    r"classe|class|fun[cç][aã]o|function|teste|test|branch|projeto|project)\b|"
    r"\b(?:refatora|refactor|renomeia|rename|roda os testes|run the tests|abre no finder|explica (?:esse|este))\b)",
    _F)

# Exploratory intent: we do not yet know exactly what we are looking for. Used to suggest the team, not to fire.
EXPLORE = re.compile(r"\b(oportunidades?|opportunit\w+|explor\w+|descobr\w+|discover\w*|mapea\w*|map out|landscape|panorama|"
                     r"ideias?|ideas?|nichos?|niches?|o que existe|what exists|pouco explorad\w+|underserved|lacunas?|gaps?)\b", _F)


def exploratory(prompt: str) -> bool:
    return bool(EXPLORE.search(prompt or ""))


NO_RESEARCH = re.compile(
    r"\b(s[oó] respond\w*|apenas respond\w*|sem pesquis\w*|n[aã]o (?:precisa )?pesquis\w*|"
    r"just answer|don['\u2019]?t (?:search|research|look up)|do not (?:search|research|look up)|"
    r"no need to (?:search|research|look up)|without (?:searching|research))\b", _F)
DEEP_RESEARCH = re.compile(
    r"\b(a fundo|pesquisa completa|pesquisa profunda|deep[- ]dive|thorough(?:ly)?|in[- ]depth|investiga[cç][aã]o completa)\b", _F)


def effort_level(prompt: str, score: int, exploratory: bool = False) -> int:
    t = prompt or ""
    if NO_RESEARCH.search(t):
        return 0
    if DEEP_RESEARCH.search(t):
        return 4
    if exploratory or score >= 7:
        return 3
    if score >= 5:
        return 2
    return 1


STRONG = {"explicit_research", "others_practice", "outdated_claim", "best_question"}


# "research" as a topic ("better at research", "a research tool") is not a request to research.
_TOPIC_RESEARCH = re.compile(r"\b(?:em|de|da|do|na|no|of|in|for|on|at|to)\s+(?:pesquis\w*|research\w*)\b"
                             r"|\b(?:pesquis\w*|research)\s+(?:tools?|agents?|plugins?|assistants?|workflows?|ferramentas?)\b", _F)
_SEGMENT = re.compile(r"(?<=[.!?;:])\s+|\n+")
LONG_WORDS = 60


def _signals(text: str):
    signals = [name for name, _w, rx in SIGNALS if rx.search(text)]
    if "explicit_research" in signals:
        hits = len(SIGNALS[0][2].findall(text))
        if hits and hits <= len(_TOPIC_RESEARCH.findall(text)):
            signals.remove("explicit_research")
    return signals


def score(prompt: str):
    """Return (score, signals) for a prompt. Higher score = more likely to need external research.

    Long prompts (task briefs, multi-paragraph instructions) are scored by their strongest sentence: words
    scattered across a brief ("research" here, "evidence" there, "plugin" elsewhere) are not one question.
    """
    text = prompt or ""
    if len(text.split()) >= LONG_WORDS:
        segments = [seg for seg in _SEGMENT.split(text) if seg.strip()]
        if len(segments) > 1:
            return max((score(seg) for seg in segments), key=lambda r: r[0])
    signals = _signals(text)
    weights = {name: w for name, w, _rx in SIGNALS}
    total = sum(weights[s] for s in signals)
    # A capability question alone is weak evidence; it only adds when something external is also present.
    if signals == ["capability_question"]:
        total = 0
    local_hits = len(LOCAL.findall(text))
    if local_hits and not (set(signals) & STRONG):
        total -= min(2 * local_hits, 4)
    # Very short prompts without strong cues are usually conversational ("ok", "sim faz").
    if len(text.split()) < 4 and not (set(signals) & STRONG):
        total -= 2
    return total, signals


def should_fire(prompt: str, threshold: int = 3):
    s, signals = score(prompt)
    return s >= threshold, s, signals
