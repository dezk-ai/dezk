"""The guest features of a desktop image revision (after an internal issue).

Host code decides what a computer's guest can do from the image revision that the computer
recorded at its start: a turn's tool runner, its notes and context exports, the browser tools,
the files service. Until 2026-11-18 the revision was a chain of one label per guest change, and
a feature was a label in it. That chain grew past 4,096 characters.

Since then the revision names its root and kernel pins, and a table of roots gives each root image its
feature labels: the labels of its parent root and the labels it adds. A new image pin adds a row.
COMMUNITY_ROOTS holds the roots of the open edition; an extension gives the rows of its own roots (ROOTS).
`image_features` reads both forms, so a computer or recovery point recorded under the chain keeps
its features. This decides feature use only; the storage check compares the whole revision.
"""
import hashlib


# The label chain of the last chain revision (root 542be027, kernel 414a5207, 2026-11-18), without the labels of the
# guest overlays (registry('guest_overlays')): the edition that has an overlay adds its labels to each root.
CHAIN = (
    'fc-1.17.0:labwc-0.9.1:sfwbar-beta13:hermes-0.21.1:overlayfs-v1:adr0055-v27:browser-find-v2:'
    'desktop-usability-v1:no-sshd-v1:guest-observation-v1:hermes-ascii-args-v1:hostname-route-v1:browser-start-v2:'
    'hermes-results-v1:follow-through-v1:python-venv-v1:tool-result-bound-v2:hermes-planning-v1:chrome-stable-v1:'
    'hermes-skills-v1:hermes-venv-v1:hermes-clarification-v1:hermes-skill-remove-v1:hermes-tool-search-v1:'
    'hermes-project-context-v1:hermes-workspace-notes-v2:hermes-lazy-installs-v1:hermes-skill-files-v1:'
    'browser-transport-v1:hermes-programmatic-reads-v1:hermes-file-undo-v1:guest-uv-v1:guest-uv-command-v1:'
    'hermes-ambient-undo-v1:hermes-host-catalog-v1:hermes-security-guidance-v1:hermes-company-plugins-v1:'
    'hermes-plugin-load-report-v1:hermes-file-undo-repair-v1:hermes-file-undo-durable-v1:hermes-runtime-0.21.5-v1:'
    'hermes-singleton-tool-call-v1:hermes-round-limit-v1:shared-visible-browser-v1:browser-unresponsive-page-v1:'
    'browser-backgrounding-v1:browser-rejection-reason-v1:browser-stalled-navigate-v1:browser-read-ready-v1:'
    'browser-slow-navigate-v1:hermes-device-copy-v1:hermes-bulk-copy-v1:hermes-bulk-retry-v1:'
    'browser-page-selection-v1:hermes-hybrid-catalog-v1:browser-attach-timeout-v1:browser-visible-tab-v1:'
    'browser-probe-budget-v1:browser-replacement-budget-v1:browser-tab-cleanup-v1:browser-oversized-reply-v1:'
    'browser-close-fence-v1:docx-skill-runtime-v1:gmail-attachments-v1:hermes-round-limit-32-v1:'
    'hermes-result-files-v1:hermes-result-pruning-v1:hermes-run-time-v1:hermes-ssh-copy-v1:browser-cdp-deadline-v1:'
    'inbound-app-relay-v1:app-relay-login-v1:app-relay-packages-v1:hermes-notes-append-v1:hermes-bot-notes-v1:'
    'browser-links-v1:chrome-ech-off-v1:browser-page-target-limit-v1:attachment-64m-v1:file-show-v1:'
    'desktop-pointer-fps20-v1:desktop-local-cursor-v1:lens-content-sharing-off-v1:'
    'hermes-stage-timing-v1:hermes-checked-bytecode-v1:desktop-start-overlap-v1:hermes-import-prewarm-v1:'
    'hermes-constructor-imports-v1:workspace-files-v1:workspace-files-upload-v1:workspace-files-manage-v1:'
    'desktop-controller-cleanup-v1:workspace-skills-v1:workspace-notes-v1:hermes-memory-profile-v1:'
    'browser-console-v2:browser-console-v3:hermes-complete-skill-bundle-v1:hermes-skill-source-identity-v1:'
    'hermes-qualified-skill-image-v1:pptx-impress-runtime-v1:hermes-guest-root-v1:workspace-files-stream-v1:'
    'workspace-files-render-v1:hermes-argument-bytes-v1:hermes-answer-bytes-v1:hermes-kernel-stdin-v1:'
    'hermes-native-mcp-v1:ubuntu-2604-v1:hermes-tool-batches-v1:hermes-proxy-mcp-tools-v1:'
    'hermes-mcp-approval-wait-v1:workspace-images-v1:guest-dns-burst-v1:hermes-web-proxy-v1:hermes-native-memory-v1:'
    'hermes-delegation-v1:hermes-native-local-mcp-v1:browser-hermes-names-v1:hermes-delegation-host-tools-v1:'
    'hermes-stale-host-tools-v1:gmail-nested-body-v1:'
    'hermes-tool-runner-v1:file-undo-large-folder-v1:hermes-tool-runner-v2:hermes-tool-runner-v3:'
    'hermes-tool-runner-v4:hermes-tool-runner-v5:hermes-private-urls-v1:overlay-boot-times-v1:hermes-no-old-path-v1:'
    'hermes-own-note-guard-v1:app-relay-stop-v1:hermes-package-bin-v1:hermes-turn-idle-v1:hermes-pip-prefix-v1:'
    'hermes-package-path-file-v1:hermes-programmatic-reads-24-v1:hermes-npm-corepack-v1:hermes-scan-reason-v1:'
    'libreoffice-calc-v1:hermes-deck-slides-v1:hermes-deck-slides-wrapped-v1:browser-click-download-v1:'
    'browser-upload-v1:browser-start-retry-v1:browser-download-no-wait-v1:browser-held-download-v1:'
    'browser-download-log-v1:browser-exit-log-v1:browser-download-events-late-v1:downloads-cache-drop-v1:'
    'browser-download-saved-name-v1:hermes-skill-copy-v1:guest-slim-v1:'
    'guest-round-limit-optional-v1:room-skill-run-v1:room-skill-relay-v1:room-skill-userns-v1:'
    'browser-scroll-panel-v1:browser-scroll-largest-v1:browser-scroll-screens-v1:browser-scroll-panel-text-v1:'
    'browser-navigate-page-v1:pkg-20261118-v1:k62-v1'
)
CHAIN_LABELS = frozenset(CHAIN.split(':'))

# docs/editions.md: each root image of the open edition, by the first 16 hex digits of its COMMUNITY_ROOT_SHA:
# (its parent root or None for the chain, the labels it adds). scripts/build_desktop_image_2604.sh builds it from a
# dezk export, so it has no label of an extension. Every pinned Community root must have a row.
COMMUNITY_ROOTS = {
    'd6e1dd4084bb1c47': (None, ('browser-scroll-end-v1', 'ssh-client-v1', 'hermes-parallel-turns-v1',
                                'browser-agent-session-v1')),
    # The Hermes guest files of this root are the Community files.
    'bf74ad35e986a0c7': ('d6e1dd4084bb1c47', ()),
    # Downloads stay ready on a disk that the host grew.
    '98a0b25bcd741075': ('bf74ad35e986a0c7', ()),
    # The kernel RPC token file of an internal merge request, the S3.8 bridge and the open start.sh.
    '26f27bd22ef1793a': ('98a0b25bcd741075', ()),
    # The weekly package and Chrome refresh of 2026-11-29.
    '5e169ee4f5e48b22': ('26f27bd22ef1793a', ()),
    # A full build without the network packages, then the weekly refresh of 2026-11-29 (SR3).
    '2beeb6b91f38aad5': ('5e169ee4f5e48b22', ()),
    # Chromium in place of Chrome, from a full build and the weekly refresh of 2026-11-29.
    'ae6337f0c2cf0e29': ('2beeb6b91f38aad5', ()),
    # The round 26 guest files: no Chrome window rule, image skills without a flag; the weekly refresh.
    '108517854dec90f2': ('ae6337f0c2cf0e29', ()),
    # Chromium 156.0.8078.129 and kernel 6.18.65 from a full build, then the weekly refresh of 2026-12-08.
    'a9bd3d8e160bc04c': ('108517854dec90f2', ()),
    # The Hermes runtime with oauthlib 4.0.1, opentelemetry-api 1.45.2 and pyasn1 0.6.5, then the 2026-12-09 snapshot.
    '137f900eb28f9a9b': ('a9bd3d8e160bc04c', ()),
    # Chromium 156.0.8078.149 and the 2026-12-15 snapshot from a full build.
    '8252c9b252b9f57b': ('137f900eb28f9a9b', ()),
    # Package refresh of 2026-12-18 (Ubuntu snapshot 20261218T000000Z, shadow-utils CVE-2026-150246).
    'ebed6850bb883397': ('8252c9b252b9f57b', ()),
    # Chromium 156.0.8078.159 without the setuid chromium-sandbox, and the 2026-12-23 snapshot, from a full build.
    '4ba69b432e5696c4': ('ebed6850bb883397', ()),
    # The browser relay, desktop and Hermes guest files of 2026-12-23 that load an optional overlay. Same packages.
    '435b31a6969e7013': ('4ba69b432e5696c4', ()),
    # python3-openpyxl for the built-in xlsx skill and the guest files of 2026-12-28, from a full build. Same snapshot.
    '60dc42c6e1c8de45': ('435b31a6969e7013', ()),
    # Weekly package refresh of 2026-12-31 (Ubuntu snapshot 20261231T000000Z), kernel 6.18.69, and 3 guest files.
    '9bac830ae62cb98f': ('60dc42c6e1c8de45', ()),
    # The guest files of 2027-01-01: the computer stores the formula results of a shown Excel file. Same packages.
    'ba53bd07eafa29af': ('9bac830ae62cb98f', ('file-show-results-v1',)),
}


def _extension_labels():
    """docs/editions.md: the root images of an extension and the labels of the guest parts that only they have:
    (the rows of the roots, the labels of the chain, {root: the labels that the root adds}). The rows of the roots
    are the ``ROOTS`` of the providers part ``image_roots``, in the form of COMMUNITY_ROOTS. The labels of each guest
    overlay (registry('guest_overlays')) and the ``image_labels`` of each tool kind (registry('tools')) are labels of
    the chain; the ``root_labels`` of a tool kind are the labels of one root. The open edition has none, so its host
    knows only the Community roots and reads no label of an extension. A Community root never has them."""
    from .extensions import registry
    from .extensions import provided
    image_roots = provided('image_roots')
    overlays = frozenset(label for overlay in registry('guest_overlays').entries() for label in overlay['labels'])
    kinds = registry('tools').entries()
    roots = {}
    for kind in kinds:
        for root, labels in kind.get('root_labels', {}).items():
            roots[root] = (*roots.get(root, ()), *labels)
    return ({} if image_roots is None else dict(image_roots.ROOTS),
            overlays | frozenset(label for kind in kinds for label in kind.get('image_labels', ())), roots)


ROOTS, EXTENSION_CHAIN_LABELS, EXTENSION_ROOT_LABELS = _extension_labels()


def _features(rows, root, extension):
    labels, seen = set(), set()
    while root is not None and root in rows and root not in seen:
        seen.add(root)
        parent, added = rows[root]
        labels.update(added)
        if extension:
            labels.update(EXTENSION_ROOT_LABELS.get(root, ()))
        if parent is None:
            labels |= CHAIN_LABELS | (EXTENSION_CHAIN_LABELS if extension else frozenset())
        root = parent
    return frozenset(labels)


def root_features(root, *, extension=True):
    """The feature labels of a root image, or an empty set for an unknown root. A Community root has no label of an
    extension; ``extension=False`` leaves them out of the labels of a root of an extension too."""
    if root in COMMUNITY_ROOTS:
        return _features(COMMUNITY_ROOTS, root, False)
    return _features(ROOTS, root, extension)


def image_features(revision):
    """The labels of a revision, with the features of the root image it names."""
    if not isinstance(revision, str):
        return frozenset()
    labels = set(revision.split(':'))
    for label in list(labels):
        if label.startswith('root-'):
            labels |= root_features(label[len('root-'):])
    return frozenset(labels)


def system_image(revision):
    """An opaque name of the system image that a revision boots: its root and kernel pins.

    A size or browser-resource label does not change it. A revision with no root or kernel pin
    (the label chain, or a test label) has none. The member's page compares it between starts to
    say that the computer was updated; it decides nothing.
    """
    if not isinstance(revision, str):
        return None
    pins = sorted(label for label in revision.split(':') if label.startswith(('root-', 'kernel-')))
    return hashlib.sha256(':'.join(pins).encode()).hexdigest()[:16] if pins else None
