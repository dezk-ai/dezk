"""Read the matched React bundle for isolated browser checks."""
from pathlib import Path
import re


def bundle():
    root = Path(__file__).resolve().parents[1]
    include = (root / 'tenancy/templates/tenancy/chat_assets.html').read_text()
    name = re.search(r"chat-assets/([^']+)", include).group(1)
    return (root / 'tenancy/static/tenancy/chat-assets' / name).read_text()


STYLE = '<style>#chat-history{display:flex;flex-direction:column;height:600px}.history-scroll{flex:1;min-height:0;overflow:auto}.history-start{min-height:44px}</style>'
