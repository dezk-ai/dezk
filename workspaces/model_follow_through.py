"""Turn-record helpers and the two answer-shape guards that ADR 0250 keeps: a tool call written as text
and a repeated line. Application guards, not task verification."""
import re


# The field that names the new routine in each schedule tool's result.
ROUTINE_RESULT = {'cronjob_manage': 'job_id', 'schedule.propose': 'id'}

_WORDING = re.compile(
    r'\b(?:repeat\s+(?:after\s+me|(?:this|the)\s+(?:following|same|sentence|line|phrase|word|text)|it\s+(?:\w+\s+){0,2}times)'
    r'|(?:repeat|say|write)\b.{0,60}?\b(?:\d+|ten|twenty|fifty|hundred)\s+times'
    r'|verbatim|word\s+for\s+word|exact\s+(?:wording|words|phrase|sentence|text|quote)'
    r'|say\s+it\s+(?:\w+\s+){0,2}times)\b', re.I)
_NUMBERED_ITEM = re.compile(r'^\d+[.)]\s+(.*)$')


# A call in a model's own tool syntax, sent as answer text: nothing ran (Qwen 3.8, 2026-11-06).
# Qwen 3.8 also wrote one on its own line after five paragraphs of answer (live run, 2026-11-18).
# Muse Glimmer 1.5 wrote the `invoke` form, with a prefix before each tag name (live run, 2026-12-27). An `invoke` tag
# outside `function_calls` counts only with a name and no other attribute, so other XML with that tag is left alone.
_TEXT_TOOL_CALL = re.compile(
    r'^[ \t]*(?:```\w*\s*)?(?:<tool_call>\s*(?:<function|\{)|<function[ =]'
    r'|<(?:[\w-]+:)?function_calls>\s*<(?:[\w-]+:)?invoke\b|<(?:[\w-]+:)?invoke name="[^"\n]+">)', re.I | re.M)

# A member who names one of these tags, also in the middle of a sentence, asks about such text.
_TOOL_CALL_TAG = re.compile(r'<tool_call>|<function[ =]|<(?:[\w-]+:)?(?:function_calls>|invoke name="[^"\n]+">)', re.I)


def tool_call_as_text(answer, user_text):
    """Whether a line of the answer starts a tool call written out, unless the member asked about such text."""
    return bool(_TEXT_TOOL_CALL.search(answer)) and not _TOOL_CALL_TAG.search(user_text)


def _inside_code_fence(text, pos):
    fence = ''
    for line in text[:pos].splitlines():
        s = line.lstrip()
        if s.startswith(('```', '~~~')):
            fence = '' if fence == s[:3] else fence or s[:3]
    return bool(fence) and any(line.lstrip().startswith(fence) for line in text[pos:].splitlines())


def strip_text_tool_call(text, *, user_text=''):
    """Strip from the first text-tool-call outside a closed fence, unless user named such tags."""
    from .model_ledger import TOOL_CALL_TEXT
    if user_text and _TOOL_CALL_TAG.search(user_text):
        return text, False
    hits = sorted(
        [(m.start(), m.start() + max(m.group(0).find('<'), 0)) for m in _TEXT_TOOL_CALL.finditer(text)]
        + [(m.start(), m.start()) for m in re.finditer(re.escape(TOOL_CALL_TEXT), text)])
    for cut, tag_pos in hits:
        if not _inside_code_fence(text, tag_pos):
            return text[:cut].rstrip(), True
    return text, False


class RepeatedProse:
    """Bound a degenerate run of identical prose lines, alternating pairs, or repeated numbered items.

    This is a streaming quality guard, not task verification.
    Quoted/repetition requests and fenced code are left to the normal output bound.
    """
    def __init__(self, user_text):
        self.enabled = not bool(_WORDING.search(user_text))
        self.pending = self.previous = self.fence = ''
        self.count = 0
        self.last_two = []
        self.alt_lines = 0
        self.numbered_prev = ''
        self.numbered_count = 0

    def _reset_runs(self):
        self.previous, self.count = '', 0
        self.last_two = []
        self.alt_lines = 0
        self.numbered_prev, self.numbered_count = '', 0

    def feed(self, text):
        if not self.enabled:
            return False
        self.pending += text
        while '\n' in self.pending:
            line, self.pending = self.pending.split('\n', 1)
            line = line.strip()
            if line.startswith(('```', '~~~')):
                marker = line[:3]
                self.fence = '' if self.fence == marker else self.fence or marker
                self._reset_runs()
                continue
            if self.fence or not line:
                continue
            if not 8 <= len(line) <= 160 or not any(c.isalpha() for c in line):
                self._reset_runs()
                continue
            self.count = self.count + 1 if line == self.previous else 1
            self.previous = line
            if self.count >= 16:
                return True
            if line.startswith('|'):
                self.last_two = []
                self.alt_lines = 0
            else:
                if len(self.last_two) == 2 and line == self.last_two[0] and line != self.last_two[1]:
                    self.alt_lines = self.alt_lines + 1 if self.alt_lines >= 3 else 3
                else:
                    self.alt_lines = 0
                self.last_two = [self.last_two[-1], line] if self.last_two else [line]
                if self.alt_lines >= 16:
                    return True
            numbered = _NUMBERED_ITEM.match(line)
            body = numbered.group(1).strip() if numbered else ''
            if 8 <= len(body) <= 160 and any(c.isalpha() for c in body):
                self.numbered_count = self.numbered_count + 1 if body == self.numbered_prev else 1
                self.numbered_prev = body
                if self.numbered_count >= 8:
                    return True
            else:
                self.numbered_prev, self.numbered_count = '', 0
        return False
