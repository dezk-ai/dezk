"""ADR 0111 model families: presentation settings resolved for one exact model.

A family groups exact model identifiers whose tool presentation is tuned
together. Membership is this explicit table. A model absent from it takes the
family of the closest earlier listed version of the same line and major version
(ADR 0111 amendment 2026-12-29), else the neutral presentation of its dialect.
A presentation is an application guard over how the same host-authorized turn
is shown to a model. It cannot change tools, schemas, approvals, authority
or evidence rules, and the model never selects it. It may choose a turn's
round limit within the platform maximum (ADR 0024 amendment 2026-09-26) and
its run time within the platform maximum (ADR 0024 amendment 2026-10-04); the
host binds each once when the turn is admitted.
"""
from dataclasses import dataclass, replace
import math
import re

from .conversations import bounded_text
from .errors import ProviderDenied
from .model_protocol import DEFAULT_TURN_ROUNDS, DEFAULT_RUN_SECONDS, MAX_ROUNDS, MAX_RUN_SECONDS, MIN_ROUND_LIMIT, MIN_RUN_SECONDS

REASONING_EFFORTS = ('none', 'low', 'medium', 'high', 'xhigh')
DIALECTS = ('anthropic-messages', 'openai-chat', 'openai-api', 'bedrock-converse')


@dataclass(frozen=True)
class Presentation:
    """One family revision. Revision 0 is the neutral presentation."""

    family: str
    revision: int = 0
    temperature: float | None = None
    top_p: float | None = None
    # OpenAI-chat servers only (vLLM extensions); other dialects refuse them.
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    # Chat-template switches a vLLM server passes to the model's template.
    enable_thinking: bool | None = None
    reasoning_effort: str | None = None
    # False turns template thinking off on the answer-only final round. Qwen
    # spent that round reasoning and ended with no answer (iteration 579).
    final_thinking: bool | None = None
    # False sends no tool declarations on the answer-only final round. With
    # tools declared and tool_choice none, vLLM parsed Qwen's tool-call text
    # out of the stream and dropped it, leaving only the role (iteration 586).
    final_tools: bool | None = None
    # True also places the final-round notice at the newest tool result. One
    # Claude Sonnet 5 final round answered with one token when the notice was
    # only in the instructions (iteration 615).
    final_notice_in_turn: bool = False
    # True lets the broker mark Anthropic prompt-cache breakpoints for this
    # family where the host enables caching for the tenant (ADR 0045
    # amendment 2026-10-07). It never changes what is sent.
    prompt_cache: bool = False
    # Host-authored text appended to the host instructions before any
    # correction. It is version-controlled and never tenant or model supplied.
    guidance: str = ''
    # Declare bridged host tools directly instead of only through tool_search.
    direct_host_tools: bool = False
    # ADR 0119 candidate only; None retains the qualified presentation.
    # Promotion requires paired evaluation evidence for the exact family.
    host_preload_count: int | None = None
    frequent_host_tools: tuple[str, ...] = ()
    # The turn's round limit within the platform maximum; None is DEFAULT_TURN_ROUNDS.
    max_rounds: int | None = None
    # The turn's run time in seconds, from the platform minimum to the
    # maximum; None is DEFAULT_RUN_SECONDS.
    run_seconds: int | None = None
    # The OpenAI API takes this family's tool calls on Chat Completions. Every other model at the OpenAI API,
    # a new or unlisted one included, uses the Responses API, which OpenAI's current models need for tools
    #.
    chat_completions: bool = False

    def __post_init__(self):
        if not isinstance(self.family, str) or not self.family or len(self.family) > 32:
            raise ProviderDenied('Invalid model family.')
        if type(self.revision) is not int or self.revision < 0:
            raise ProviderDenied('Invalid model family revision.')
        for value, high in ((self.temperature, 2.0), (self.top_p, 1.0)):
            if value is not None and (type(value) is not float or not math.isfinite(value)
                                      or not 0.0 <= value <= high):
                raise ProviderDenied('Invalid model family sampling setting.')
        if self.top_k is not None and (type(self.top_k) is not int or not 1 <= self.top_k <= 1000):
            raise ProviderDenied('Invalid model family sampling setting.')
        for value, low, high in ((self.min_p, 0.0, 1.0), (self.presence_penalty, -2.0, 2.0)):
            if value is not None and (type(value) is not float or not math.isfinite(value)
                                      or not low <= value <= high):
                raise ProviderDenied('Invalid model family sampling setting.')
        if self.enable_thinking is not None and type(self.enable_thinking) is not bool:
            raise ProviderDenied('Invalid model family template setting.')
        if self.reasoning_effort is not None and self.reasoning_effort not in REASONING_EFFORTS:
            raise ProviderDenied('Invalid model family template setting.')
        if self.final_thinking not in (None, False) or self.final_tools not in (None, False):
            raise ProviderDenied('Invalid model family template setting.')
        if not isinstance(self.guidance, str):
            raise ProviderDenied('Invalid model family guidance.')
        if self.guidance:
            bounded_text(self.guidance, 4096)
        if type(self.final_notice_in_turn) is not bool or type(self.prompt_cache) is not bool:
            raise ProviderDenied('Invalid model family template setting.')
        if type(self.chat_completions) is not bool:
            raise ProviderDenied('Invalid model family wire API.')
        if type(self.direct_host_tools) is not bool:
            raise ProviderDenied('Invalid model family tool presentation.')
        if (self.host_preload_count is not None and
                (type(self.host_preload_count) is not int or self.host_preload_count not in (0, 3, 5))):
            raise ProviderDenied('Invalid model family preload count.')
        if (type(self.frequent_host_tools) is not tuple or len(self.frequent_host_tools) > 16
                or len(set(self.frequent_host_tools)) != len(self.frequent_host_tools)
                or any(type(name) is not str or not name or len(name) > 64
                       for name in self.frequent_host_tools)):
            raise ProviderDenied('Invalid model family preload names.')
        if self.max_rounds is not None and (type(self.max_rounds) is not int
                                            or not MIN_ROUND_LIMIT <= self.max_rounds <= MAX_ROUNDS):
            raise ProviderDenied('Invalid model family round limit.')
        if self.run_seconds is not None and (type(self.run_seconds) is not int
                                             or not MIN_RUN_SECONDS <= self.run_seconds <= MAX_RUN_SECONDS):
            raise ProviderDenied('Invalid model family run time.')
        # The round limit, run time, sampling and reasoning effort are an administrator's settings of one
        # model, not measured presentation: a neutral presentation takes them too (ADR 0289).
        if self.revision == 0 and (self.enable_thinking is not None
                                   or self.guidance or self.direct_host_tools
                                   or self.host_preload_count is not None or self.frequent_host_tools
                                   or self.final_thinking is not None or self.final_tools is not None
                                   or self.final_notice_in_turn or self.prompt_cache):
            raise ProviderDenied('A neutral model family revision carries no settings.')

    def server_settings(self):
        """The OpenAI-chat server extensions this revision sets."""
        return {key: value for key, value in (
            ('top_k', self.top_k), ('min_p', self.min_p), ('presence_penalty', self.presence_penalty),
            ('enable_thinking', self.enable_thinking), ('reasoning_effort', self.reasoning_effort),
            ('final_thinking', self.final_thinking))
            if value is not None}

    @property
    def round_limit(self):
        """The round limit a turn presented this way is admitted with."""
        return DEFAULT_TURN_ROUNDS if self.max_rounds is None else self.max_rounds

    @property
    def run_limit(self):
        """The run time in seconds a turn presented this way is admitted with."""
        return DEFAULT_RUN_SECONDS if self.run_seconds is None else self.run_seconds

    def versioned(self, version):
        """The profile version of this presentation, as the ledger and the audit sink take it."""
        return version if self.revision == 0 else f'{version}+{self.family}-r{self.revision}'


NEUTRAL = {dialect: Presentation('neutral') for dialect in DIALECTS}

# Exact provider model identifiers per dialect. Adding an identifier here is a
# promotion decision under ADR 0112, taken after its tool-use qualification.
MEMBERS = {
    'anthropic-messages': {
        'claude-haiku-4-5-20251001': 'claude-haiku',
        'claude-haiku-5-5': 'claude-haiku-5',
        'claude-opus-5-5': 'claude-thinking',
        'claude-sonnet-5': 'claude-sonnet',
        'claude-sonnet-5-5': 'claude-thinking',
    },
    'openai-chat': {
        'qwen3.8-flash-next': 'qwen-flash',
        'qwen3.8-flash-next-ud-iq4_xs': 'qwen-flash',
    },
    # The OpenAI API itself (ADR 0111 compatibility variant of openai-chat).
    'openai-api': {
        'gpt-5.5': 'gpt',
        'gpt-5.6-luna': 'gpt-luna',
        # An internal change candidates: GPT-6 calls tools on Chat Completions only with
        # reasoning_effort none, so the neutral profile is refused before
        # inference. They take the gpt-luna settings until qualified.
        'gpt-6-luna': 'gpt-luna',
        'gpt-6-sol': 'gpt-luna',
        # GPT-6.1 and GPT-6.2 refuse tool calls on Chat Completions.
        'gpt-6.1-sol': 'gpt-responses',
        'gpt-6.1-terra': 'gpt-responses',
        'gpt-6.2-sol': 'gpt-responses',
        'gpt-6.2-astra': 'gpt-responses',
        # GPT-6 Astra has no `none` effort, the only level at which GPT-6
        # calls tools on Chat Completions; its neutral turn was refused (HTTP 400).
        'gpt-6-astra': 'gpt-responses',
    },
}

# Owner, 2026-11-14: each family at the platform round limit moves from 32 to 100 rounds, and its
# revision rises by one.
# The current revision of each family. A family at revision 0 presents
# exactly as the neutral profile of its dialect.
# One call per round made a GitLab review take a round for every merge request
# (Qwen nine, gpt-luna twenty-nine of its 32; iterations 541 and 544,
# 2026-10-03); the broker runs up to MAX_TOOL_CALLS calls from one response.
BATCH_READS = (
    '# Independent reads\n'
    'When several reads do not depend on each other, request them together in one response, '
    'up to eight tool calls — including independent deferred reads through tool_call: for example '
    'read every merge request, message or file a search returned in one response, not one per round. '
    'Wait for results only when the next call needs them.')

# Qwen cited items by shortened identifiers ("calendar:event/46986qch...",
# "drive:file/1XYz_ocW...@version/31"), which name nothing the host read, and
# its answers were shown Evidence incomplete (iterations 592 and 598).
EXACT_CITATIONS = (
    '# Citations\n'
    'Cite an item with its citation exactly as the tool result gave it, in full. '
    'Never shorten, abbreviate or elide part of an identifier.')

VERIFY_IN_OUTPUT = (
    '# Verification in tool output\n'
    'When a request asks for a check, a confirmation line, or a token to be printed only after '
    'something succeeds, put the check and that output in the same tool command, for example '
    '`test ... && echo TOKEN`, so the tool result shows it. '
    'Writing the token only in your reply does not verify anything.')

FINISH_THE_WORK = (
    '# Finishing the work\n'
    'A turn ends only when a Host notice says that this is the final round. '
    'The limit on tool calls in one response is not a limit on rounds, and a round number alone '
    'is no reason to stop. Keep working until the request is done; do not stop to offer the steps '
    'that remain, and do not tell the member that you reached a limit unless a Host notice says so.')

FAMILIES = {
    ('anthropic-messages', 'claude-haiku'): Presentation('claude-haiku', 2, direct_host_tools=True,
                                                         guidance=VERIFY_IN_OUTPUT),
    # Claude-haiku with the platform round limit and 600-second turns, as claude-thinking.
    # On the neutral presentation Haiku 5.5 never opened the skill catalog for a casual
    # dashboard, and on dev iteration 1320 it built an 8-slide deck, called the undeclared
    # `file_show`, and reached the eighth round before it found `file.show`.
    # Revision 2 added a "Skills first" line. On dev iteration 1337 Haiku 5.5 quoted it and still
    # wrote its own file in 3 of 3 casual dashboard runs. Revision 3 removes it; the owner accepted
    # this as a Haiku 5.5 limit (2026-10-31).
    # Revision 4: Haiku 5.5 ended turns by itself after 7 to 11 of 32 rounds and named a
    # limit that does not exist; the ledger shows no wrap-up or final round for those turns.
    ('anthropic-messages', 'claude-haiku-5'): Presentation('claude-haiku-5', 5, direct_host_tools=True, max_rounds=100,
                                                           run_seconds=600,
                                                           guidance=VERIFY_IN_OUTPUT + '\n\n' + FINISH_THE_WORK),
    # The Claude models that always think, formerly the neutral claude-opus family.
    # Revision 1: the platform round limit and 600-second turns, as claude-sonnet revision 5.
    # At the default eight rounds, Opus 5.5 built a dashboard page and stopped before it
    # showed it, and Sonnet 5.5 paused after its answer (dev, 2026-10-29). Pinned Hermes
    # sets no tool-call limit (run_agent.py max_iterations). Thinking forbids full direct host
    # tool rewriting and temperature, and the broker keeps every notice out of signed thinking
    # history, so the family sets none of those.
    # Revision 3: preload up to five hinted/relevant host tools directly (ADR 0119), replaying
    # their native tool names from AnthropicProfileV2._tool_replay so signed thinking blocks match.
    ('anthropic-messages', 'claude-thinking'): Presentation('claude-thinking', 3, max_rounds=100, run_seconds=600,
                                                            host_preload_count=5),
    # Revision 2: the family runs to the platform maximum like gpt-luna and qwen-flash;
    # at the default eight rounds every skill run paused (iteration 613, 2026-10-06).
    # Revision 3: the final-round notice also reaches the newest tool result (iteration 615).
    # Revision 4: bounded source checks. On iteration 629 every ir-research run spent its
    # rounds on unreachable pages and then withheld the deliverable instead of sending it
    # with the gaps labelled.
    # Revision 5: 600-second turns. On iteration 631 two daily-finance runs ended on time,
    # not rounds: about seven seconds a provider round left 28 and 21 rounds in 300 seconds.
    # Revision 6: prompt-cache breakpoints where the host enables caching (ADR 0045, 2026-10-07).
    # Revision 7: a wrap-up notice means finish, not stop. On iteration 636 a daily-finance run
    # gathered every input, got the round-24 notice, and ended offering to continue unsent.
    # Revision 8: generated files in one code step. On iteration 660 two daily-finance runs wrote
    # the HTML report piecewise with write_file, ran out of rounds or hit its overwrite guard, unsent.
    # Revision 9: fewer rounds per step. On iteration 662 two of three daily-finance runs needed a
    # Continue: four or five rounds viewed skill files one at a time, one run spent six comparing
    # files it was told to save, four to seven read the bot's own earlier report emails, and seven
    # to nine wrote the HTML in chunks, because the whole document does not fit one 4,096-token
    # response. A short script formats the saved data instead.
    # Revision 11: the mail search advice names no query syntax of one mail provider.
    ('anthropic-messages', 'claude-sonnet'): Presentation('claude-sonnet', 11, direct_host_tools=True, max_rounds=100,
                                                          run_seconds=600, final_notice_in_turn=True,
                                                          prompt_cache=True, guidance=(
        VERIFY_IN_OUTPUT + '\n\n'
        '# Bounded source checks\n'
        'When a page or source cannot be reached or read after two attempts, stop trying it. '
        'Finish the requested deliverable with what you verified, and mark each unchecked source '
        'as not checked, with the reason. '
        'A source you could not check never blocks a requested send or file; only withhold the '
        'deliverable when the request itself says to.\n\n'
        '# Finishing near the limit\n'
        'A host notice that the turn is nearing its round or time limit means finish now, not stop. '
        'Skip further gathering, build the requested deliverable from what you already have, '
        'complete the requested send or file, and then report what is missing. '
        'Do not end the turn by offering to continue in a new turn while rounds remain.\n\n'
        '# Fewer rounds per step\n'
        'When a skill links several files, view them all in one round, in parallel. '
        'When it says to save files, write them all in one execute_code call that replaces any '
        'earlier copies; do not read or compare existing copies first. '
        'When searching mail for items to report, leave out mail you sent yourself, '
        'and read at most the five likeliest messages in one round.\n\n'
        '# Generated files from saved data\n'
        'One response holds about 4,000 tokens, so never type a finished document such as an HTML '
        'report into a tool call. '
        'Build it in one execute_code call whose short script reads the data already saved in '
        'workspace files, such as a generator\'s report, formats it in a loop, adds the few facts '
        'that exist only in this conversation, and writes the file once. '
        'Do not build it across several write_file calls; write_file will not overwrite a file you '
        'have not read in full, even one you wrote earlier in this turn.')),
    ('openai-api', 'gpt'): Presentation('gpt', 1, direct_host_tools=True, guidance=VERIFY_IN_OUTPUT,
                                        chat_completions=True),
    # Revision 10: the Responses API, as pinned Hermes uses it. The same requests with tools gave their first output
    # after 0.40 s, and after 0.69 s on Chat Completions.
    ('openai-api', 'gpt-luna'): Presentation('gpt-luna', 10, reasoning_effort='none', max_rounds=100,
        # ADR 0119 candidate under evaluation (2026-10-03): up to five hinted
        # host tools are declared directly so a skill skips tool discovery.
        host_preload_count=5,
        guidance=(
            '# Browser task completion\n'
            'When the user asks for a browser sequence, perform each requested interaction in order. '
            'A search result or prior page read does not replace a requested click or type action. '
            'Read the destination page after the last interaction before answering from that page. '
            'If a step cannot run, say which step failed instead of claiming the page was checked.\n\n'
            + BATCH_READS)),
    # GPT-6.1 calls tools only on the Responses API, at any effort.
    # Revision 1: the platform round limit and 600-second turns, as claude-thinking.
    # Revision 3: default reasoning effort raised from low to medium (ADR 0289 section 5).
    # Revision 4: preload up to five hinted/relevant host tools directly, matching gpt-luna (ADR 0119),
    # so common connector and skill tools carry native JSON schemas without a tool_search/tool_describe round.
    ('openai-api', 'gpt-responses'): Presentation('gpt-responses', 4, reasoning_effort='medium', max_rounds=100,
                                                  run_seconds=600, host_preload_count=5),
    # Eight rounds ended a GitLab review on its answer round after two refused
    # argument guesses (iteration 539, 2026-10-03); the platform maximum
    # matches gpt-luna. At about 14 s a round, long skills reached the 300 s
    # run deadline (runs ffa78c4c, 6ae854bc and 552d4b1e stopped at 295-299 s);
    # the family runs to the platform maximum (ADR 0024 amendment 2026-10-04).
    # Revision 6: the answer-only final round runs without template thinking;
    # two of five iteration 579 skill runs ended there with output tokens and
    # no answer text.
    # Revision 7: the answer-only round also declares no tools (iteration 586:
    # its stream carried only the role while the model spent output tokens).
    # Revision 8: citations are copied in full (iterations 592 and 598).
    ('openai-chat', 'qwen-flash'): Presentation('qwen-flash', 10, direct_host_tools=True, max_rounds=100,
                                                run_seconds=900, guidance=BATCH_READS + '\n\n' + EXACT_CITATIONS,
                                                final_thinking=False, final_tools=False),
}


# The reasoning efforts an administrator may choose for a family's models
# ADR 0112 amendment of 2026-10-29: only the levels its wire accepts with
# tools on this platform's adapter. GPT-6 calls tools on Chat Completions only at
# `none`; a higher level waits for a Responses API transport.
# Reasoning Responses API models (such as gpt-6-astra, gpt-6.2-sol, gpt-6.2-astra)
# refuse `none`, so `gpt-responses` offers `low` through `xhigh`; existing saved
# `none` endpoints clamp to `low`, agent overrides drop back to the model default,
# and truncation retries (`lean_template`) fall back to `low`.
ADMIN_EFFORTS = {('openai-api', 'gpt-luna'): ('none',),
                 ('openai-api', 'gpt-responses'): ('low', 'medium', 'high', 'xhigh'),
                 # ADR 0289 section 9: a self-hosted model with no measured family. Ollama, vLLM and llama-server
                 # take these levels; an administrator checks that the model honours the one they choose.
                 ('openai-chat', None): ('none', 'low', 'medium', 'high')}


# ADR 0289: the presentations an administrator may choose for a model name that MEMBERS does not
# list, with the words the Models page shows. A listed name keeps its measured family.
BEHAVES_LIKE = {
    'anthropic-messages': (('claude-haiku-5', 'Claude Haiku 5.5'), ('claude-thinking', 'Claude Sonnet or Opus 5.5'),
                           ('claude-sonnet', 'Claude Sonnet 5'), ('claude-haiku', 'Claude Haiku 4.5')),
    'openai-chat': (('qwen-flash', 'Qwen 3.8 Flash on vLLM'),),
    'openai-api': (('gpt-responses', 'GPT-6.1 / 6.2 (Responses API)'), ('gpt-luna', 'GPT-6 (no reasoning)'), ('gpt', 'GPT-5.5')),
}


# A provider's model name: its line around one version, such as claude-sonnet-5-6, gpt-6.2-sol or
# claude-haiku-4-5-20251001. The name of a self-hosted model is the operator's, so it has no line.
VERSIONED = re.compile(r'((?:claude-[a-z]+|gpt)-)(\d{1,2})(?:[.-](\d{1,2}))?(-[a-z]+)?(?:-\d{8}|-\d{4}-\d{2}-\d{2})?')


def _line_and_version(model):
    found = VERSIONED.fullmatch(model) if isinstance(model, str) else None
    return ((found[1], found[4]), (int(found[2]), int(found[3] or 0))) if found else (None, None)


def inherited_family(dialect, model):
    """The family of the closest earlier listed version of the same line and major version, or None."""
    line, version = _line_and_version(model)
    if line is None or dialect not in ('anthropic-messages', 'openai-api'):
        return None
    earlier = [(known, family) for name, family in MEMBERS.get(dialect, {}).items()
               for known_line, known in (_line_and_version(name),)
               if known_line == line and known[0] == version[0] and known <= version]
    return max(earlier)[1] if earlier else None


def chosen_family(dialect, model, family=None):
    """The family a model runs with: its measured one when MEMBERS lists the name, else the
    administrator's choice from BEHAVES_LIKE (ADR 0289), else the one it inherits from an earlier
    version, else None for the neutral presentation."""
    known = MEMBERS.get(dialect, {}).get(model)
    if known is not None:
        return known
    if family in {key for key, _ in BEHAVES_LIKE.get(dialect, ())}:
        return family
    return inherited_family(dialect, model)


def admin_efforts(dialect, model, thinking='', efforts=(), family=None):
    """The levels an administrator may set for this exact model, low to high.

    An Anthropic model takes what its connection test read from the provider:
    `none` when thinking can be off, and the effort levels, unless its family
    presents it with a temperature or direct host tools, which thinking forbids.
    Any other model takes its family's declared levels."""
    if dialect == 'anthropic-messages':
        presentation = resolve(dialect, model, family, thinks=True)
        levels = () if presentation.temperature is not None or presentation.direct_host_tools else tuple(efforts)
        return (('none',) if thinking == 'optional' else ()) + levels
    return ADMIN_EFFORTS.get((dialect, chosen_family(dialect, model, family)), ())


def with_turn_limits(presentation, endpoint):
    """ADR 0289: the presentation with the administrator's round limit and run time of this model, and the
    version suffix that records them; unchanged and '' when the model has neither."""
    rounds, seconds = endpoint.get('rounds'), endpoint.get('run_seconds')
    if rounds is None and seconds is None:
        return presentation, ''
    changed = replace(presentation, **({'max_rounds': rounds} if rounds is not None else {}),
                      **({'run_seconds': seconds} if seconds is not None else {}))
    return changed, (f'+rounds-{rounds}' if rounds is not None else '') + (f'+time-{seconds}' if seconds is not None else '')


# ADR 0289: the sampling fields an administrator may set for a self-hosted model.
SAMPLING_FIELDS = ('temperature', 'top_p', 'top_k', 'min_p', 'presence_penalty')


def with_sampling(presentation, endpoint):
    """ADR 0289: the presentation with the administrator's sampling of this model in place of the family's,
    and the version suffix that records it; unchanged and '' when the model has none."""
    chosen = endpoint.get('sampling')
    if not chosen:
        return presentation, ''
    import hashlib, json
    digest = hashlib.sha256(json.dumps(chosen, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:12]
    return replace(presentation, **chosen), f'+sampling-{digest}'


def resolve(dialect, model, family=None, *, thinks=False):
    """The presentation for one exact model; for a name MEMBERS does not list, the family an
    administrator chose (ADR 0289) or the one of an earlier version; the dialect's neutral one otherwise.
    A model that `thinks` does not inherit a family that forbids thinking: it would refuse every turn."""
    if dialect not in DIALECTS or not isinstance(model, str):
        raise ProviderDenied('Invalid model family lookup.')
    chosen = chosen_family(dialect, model, family)
    presentation = NEUTRAL[dialect] if chosen is None else FAMILIES[(dialect, chosen)]
    inherited = model not in MEMBERS.get(dialect, {}) and chosen != family
    if thinks and inherited and (presentation.direct_host_tools or presentation.temperature is not None):
        return NEUTRAL[dialect]
    return presentation
