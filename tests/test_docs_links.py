"""Every relative link in the documentation has to resolve.

A link that points at a file that does not exist is a broken promise to the
reader: the document tells them where something is, and there is nothing
there. The check is a test, so a broken link fails the suite instead of
surviving until somebody follows it.

Both the file and the anchor of a link are checked. The anchor matters as
much as the file: a link to a heading that was renamed is as dead as a link
to a file that was deleted.
"""
import pathlib

import pytest

from docs_scan import (
    REPO_ROOT,
    anchors_of,
    is_external,
    links,
    markdown_files,
)


def _resolve(target, source):
    """The path a relative link target points at.

    A target that is a plain fragment points at the file itself.
    """
    if target.startswith('/'):
        return None
    if target.startswith('#'):
        return source
    target = target.split('#', 1)[0].split('?', 1)[0]
    if not target:
        return None
    return (source.parent / target).resolve()


def _relative_to_root(path):
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _markdown_files():
    return markdown_files()


@pytest.mark.parametrize('path', _markdown_files(), ids=_relative_to_root)
def test_relative_links_resolve(path):
    """Every relative link of every Markdown file points at something real."""
    text = path.read_text(encoding='utf-8')
    broken = []
    for target in links(text):
        if is_external(target):
            continue
        resolved = _resolve(target, path)
        if resolved is None:
            broken.append(f'{target} (absolute path)')
            continue
        if not resolved.exists():
            broken.append(f'{target} (no such file)')
            continue
        anchor = target.split('#', 1)[1] if '#' in target else ''
        if anchor and resolved.suffix == '.md':
            anchors = anchors_of(resolved.read_text(encoding='utf-8'))
            if anchor not in anchors:
                broken.append(f'{target} (no such heading)')
    assert not broken, (
        f'{_relative_to_root(path)} links to {broken}; '
        'every relative link has to resolve to a file and a heading that exist'
    )


def test_the_link_check_finds_the_files_it_is_meant_to_check():
    """The guard reads the documentation of the repository, not an empty set."""
    files = _markdown_files()
    names = {path.name for path in files}
    assert 'README.md' in names
    assert 'SKILL.md' in names
    assert len(files) >= 5
