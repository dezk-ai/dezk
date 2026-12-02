"""docs/editions.md (amendment of 2026-11-26): the template blocks of the ``web`` registry (``workspaces.extensions``).

An extension may add template blocks to a server-rendered page.
A page names a place for blocks with a slot name, for example ``{% extension_blocks 'page.cards' %}``.
An entry of the ``web`` registry maps a slot name to the names of its templates (``template_blocks``).
The tag renders each template of each entry for the slot, with the page context and the keyword values of the tag,
as ``{% include %}`` does.
The filter ``has_extension_blocks`` tells a page whether a slot has a block, so the page can show its own text when
it has none.

Order.
The blocks of one slot are in the order of the registry entries, and then in the order of the names of one entry.

Failure semantics.
The open edition has no entry, so a slot renders nothing and ``has_extension_blocks`` is False.
An entry that names a feature group (``group``) adds its blocks only when the edition offers that group
(``tenancy.edition_features.enabled``).
A template name that is not a string, or a template that does not exist, raises at render, as an include does.

Claim class.
This is presentation, an application guard of the web process; it grants nothing and is not a security boundary.
"""
from django import template
from django.template.base import token_kwargs
from django.utils.safestring import mark_safe

register = template.Library()


def slot_templates(slot):
    """The template names of the blocks of ``slot`` that this edition offers, in their order."""
    from workspaces.extensions import registry
    from tenancy.edition_features import enabled
    names = []
    for entry in registry('web').entries():
        if 'group' in entry and not enabled(entry['group']):
            continue
        listed = entry.get('template_blocks', {}).get(slot, ())
        if type(listed) is not tuple or any(type(name) is not str for name in listed):
            raise template.TemplateSyntaxError(f'The template blocks of slot {slot!r} must be a tuple of names.')
        names.extend(listed)
    return tuple(names)


@register.filter
def has_extension_blocks(slot):
    """Whether an extension adds a block to ``slot``."""
    return bool(slot_templates(slot))


class ExtensionBlocksNode(template.Node):
    def __init__(self, slot, values):
        self.slot = slot
        self.values = values

    def render(self, context):
        slot = self.slot.resolve(context)
        values = {name: value.resolve(context) for name, value in self.values.items()}
        rendered = []
        for name in slot_templates(slot):
            block = context.template.engine.get_template(name)
            with context.push(**values):
                rendered.append(block.render(context))
        return mark_safe(''.join(rendered))


@register.tag
def extension_blocks(parser, token):
    """``{% extension_blocks 'slot' name=value ... %}``: render the blocks that extensions add to the slot."""
    bits = token.split_contents()
    if len(bits) < 2:
        raise template.TemplateSyntaxError('extension_blocks takes a slot name.')
    remaining = bits[2:]
    values = token_kwargs(remaining, parser, support_legacy=False)
    if remaining:
        raise template.TemplateSyntaxError('extension_blocks takes only name=value arguments after the slot name.')
    return ExtensionBlocksNode(parser.compile_filter(bits[1]), values)
