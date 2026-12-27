"""Turn-record helpers and the two answer-shape guards that ADR 0250 keeps: a tool call written as text
and a repeated line. Application guards, not task verification."""
import re


# The field that names the new routine in each schedule tool's result.
ROUTINE_RESULT = {'cronjob_manage': 'job_id', 'schedule.propose': 'id'}

_WORDING = re.compile(r'\b(?:say|quote|repeat|translate|rewrite|wording|phrase|sentence|dialogue)\b', re.I)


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


class RepeatedProse:
    """Bound a degenerate run of identical prose lines, independent of delta size.

    This is a streaming quality guard, not task verification.
    Quoted/repetition requests and fenced code are left to the normal output bound.
    """
    def __init__(self, user_text):
        self.enabled = not bool(_WORDING.search(user_text))
        self.pending = self.previous = self.fence = ''
        self.count = 0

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
                self.previous, self.count = '', 0
                continue
            if self.fence or not line:
                continue
            if not 8 <= len(line) <= 160 or not any(c.isalpha() for c in line):
                self.previous, self.count = '', 0
                continue
            self.count = self.count + 1 if line == self.previous else 1
            self.previous = line
            if self.count >= 16:
                return True
        return False
