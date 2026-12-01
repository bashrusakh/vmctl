"""Reading the documentation the way a reader reads it.

The two documentation guards - the link check and the command check - both
have to know what the Markdown files actually say: which links they contain
and which `vmctl` commands and options they document.

This module extracts that. It is deliberately strict about what counts as a
*documented command*: only a fenced code block or an inline code span is
read as a command, because prose that mentions the tool ("the `vmctl` runtime
user") is not a command an operator can run. Inside a code block, a `vmctl`
is a command only where a command can stand: at the start of a line, after a
shell separator, or as the last element of a path to the program.
"""
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# The directories that are not part of the repository's documentation.
SKIP_DIRS = {'.git', '.pytest_cache', '.graymatter', 'node_modules', '__pycache__'}

# A fenced code block, with its language.
FENCE_RE = re.compile(r'^(?P<indent>[ ]{0,3})(?P<fence>```+|~~~+)(?P<lang>[^\s`]*)')

# An inline code span.
INLINE_CODE_RE = re.compile(r'(?<!`)(?P<ticks>`+)(?P<content>[^`\n]*?)(?P=ticks)(?!`)')

# A subcommand name.
SUBCOMMAND_RE = re.compile(r'^[a-z][a-z0-9-]*$')

# A long option. The lookbehind keeps an option that is part of a longer
# name (`x--y`) from being read as one.
OPTION_RE = re.compile(r'(?<![\w-])--(?P<name>[a-z][a-z0-9-]*)')

# A whitespace-separated token of a line, with its position.
TOKEN_RE = re.compile(r'\S+')

# The annotation of a file listing: `bin/vmctl    the program: the CLI`.
ANNOTATION_RE = re.compile(r'^.*[A-Za-z0-9][^\s]*:$')

# The shell separators that end a command.
SEPARATORS = {'|', '||', '&&', ';', '&'}

# An inline Markdown link, and a link reference definition.
INLINE_LINK_RE = re.compile(r'!?\[[^\]]*\]\(\s*(?P<target>[^)\s]+)(?:\s+"[^"]*")?\s*\)')
REFERENCE_DEF_RE = re.compile(
    r'^[ ]{0,3}\[(?P<label>[^\]]+)\]:\s*(?P<target>\S+)', re.MULTILINE
)

# A scheme that makes a link external.
EXTERNAL_SCHEME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]*:')

# The heading that documents the options of the CLI itself.
GLOBAL_HEADING = 'global options'


def markdown_files(root=None):
    """Every Markdown file of the repository, in a stable order."""
    root = pathlib.Path(root) if root is not None else REPO_ROOT
    files = []
    for path in root.rglob('*.md'):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return sorted(files)


def _fenced_blocks(text):
    """The content of every fenced code block of a Markdown file."""
    blocks = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = FENCE_RE.match(lines[index])
        if not match:
            index += 1
            continue
        fence = match.group('fence')
        body = []
        index += 1
        while index < len(lines):
            line = lines[index]
            index += 1
            stripped = line.strip()
            if stripped.startswith(fence[0] * len(fence)):
                break
            body.append(line)
        blocks.append('\n'.join(body))
    return blocks


def _inline_spans(text):
    """The content of every inline code span of a Markdown file."""
    return [match.group('content') for match in INLINE_CODE_RE.finditer(text)]


def code_units(text):
    """The code of a Markdown file, as the units the guard reads them."""
    units = []
    for block in _fenced_blocks(text):
        # A line that ends with a backslash continues the next one: the two
        # lines are one command.
        joined = []
        for line in block.split('\n'):
            if joined and joined[-1].rstrip().endswith('\\'):
                joined[-1] = joined[-1].rstrip()[:-1] + ' ' + line.strip()
            else:
                joined.append(line)
        units.extend(joined)
    units.extend(_inline_spans(text))
    return units


def _program_tokens(line):
    """The tokens of a line that name the vmctl program, with their position.

    A token names the program when it is `vmctl` or a path that ends in
    `/vmctl`. A `vmctl` that is part of a longer name - `vmctl-runner`,
    `hermes-vmctl`, `vmctl.yaml` - is not the program.
    """
    tokens = [(match.group(), match.start(), match.end()) for match in TOKEN_RE.finditer(line)]
    found = []
    for index, (token, start, end) in enumerate(tokens):
        if token == 'vmctl':
            found.append((index, start, end, False))
        elif token.endswith('/vmctl'):
            found.append((index, start, end, True))
    return tokens, found


def _is_command_position(tokens, index, is_path):
    """Whether the token at `index` stands where a command can stand."""
    if is_path:
        # A path to the program: `... /bin/vmctl create`.
        return True
    if index == 0:
        return True
    return tokens[index - 1][0] in SEPARATORS


def _is_annotation(token):
    """Whether a token is the annotation of a file listing.

    A listing of the files of a repository names a file and then says what
    it is: `bin/vmctl    the program: the CLI ...`. The annotation tells the
    two apart, and it is what keeps a listing from being read as a command.
    """
    return bool(ANNOTATION_RE.match(token))


def _line_invocations(line):
    """The invocations of one line.

    Each invocation is a `(subcommand, options, span)` triple, where `options`
    is the set of the long options of the invocation and `span` is the range
    of the line the invocation covers.
    """
    tokens, candidates = _program_tokens(line)
    found = []
    for index, start, end, is_path in candidates:
        if not _is_command_position(tokens, index, is_path):
            continue
        if index + 1 >= len(tokens):
            continue
        sub = tokens[index + 1][0]
        if not SUBCOMMAND_RE.match(sub):
            continue
        if index + 2 < len(tokens) and _is_annotation(tokens[index + 2][0]):
            continue
        options = set()
        last = index + 2
        while last < len(tokens) and tokens[last][0] not in SEPARATORS:
            match = OPTION_RE.search(tokens[last][0])
            if match:
                options.add('--' + match.group('name'))
            last += 1
        span_end = tokens[last - 1][2] if last > index + 2 else end
        found.append((sub, options, (start, span_end)))
    return tokens, found


def invocations(text):
    """Every `vmctl <subcommand>` invocation of a Markdown file.

    Each invocation is a `(subcommand, options)` pair, where `options` is the
    set of the long options of the invocation.
    """
    found = []
    for unit in code_units(text):
        for line in unit.split('\n'):
            _tokens, invocations_here = _line_invocations(line)
            for sub, options, _end in invocations_here:
                found.append((sub, options))
    return found


def _headings(text):
    """The headings of a Markdown file, as `(level, title)` pairs."""
    found = []
    inside_fence = False
    fence = ''
    for line in text.splitlines():
        match = FENCE_RE.match(line)
        if match:
            if not inside_fence:
                inside_fence = True
                fence = match.group('fence')
            elif line.strip().startswith(fence[0] * len(fence)):
                inside_fence = False
            continue
        if inside_fence:
            continue
        if line.startswith('#'):
            stripped = line.lstrip('#').strip()
            level = len(line) - len(line.lstrip('#'))
            found.append((level, stripped))
    return found


def _command_of_heading(title, commands=None):
    """The command a heading documents, if it names one.

    Only a heading that *is* the command names one: `## vmctl create`
    documents the create command, while `## vmctl operations` is a sentence
    about the tool and documents nothing. The heading that names the options
    of the CLI itself is named `Global options`.

    `commands` are the names the CLI has. A heading that names a word the
    CLI does not have is not a command section, whatever the word looks
    like.
    """
    stripped = title.strip()
    if stripped.lower() == GLOBAL_HEADING:
        return GLOBAL_HEADING
    match = re.fullmatch(r'`?vmctl\s+([a-z][a-z0-9-]*)`?', stripped)
    if not match:
        return None
    name = match.group(1)
    if commands is not None and name not in commands:
        return None
    return name


def sections(text, commands=None):
    """The sections of a Markdown file that document one command.

    A section is a `(command, options)` pair, where `command` is the command
    the heading of the section names and `options` is the set of the long
    options the section mentions. A heading that names no command contributes
    nothing.

    `commands` are the names the CLI has; a heading that names another word
    is not a command section.

    An option that belongs to an invocation of its own is not counted here:
    `vmctl delete <name> --force` inside the section of another command
    documents the option of the delete.
    """
    lines = text.splitlines()
    inside_fence = False
    fence = ''
    headings = []
    for line in lines:
        match = FENCE_RE.match(line)
        if match:
            if not inside_fence:
                inside_fence = True
                fence = match.group('fence')
            elif line.strip().startswith(fence[0] * len(fence)):
                inside_fence = False
            headings.append(None)
            continue
        if inside_fence:
            headings.append(None)
            continue
        if line.startswith('#'):
            stripped = line.lstrip('#').strip()
            level = len(line) - len(line.lstrip('#'))
            headings.append((level, stripped))
        else:
            headings.append(None)

    # The command every heading names, and the options of its section.
    results = []
    for index, heading in enumerate(headings):
        if heading is None:
            continue
        command = _command_of_heading(heading[1], commands)
        if not command:
            continue
        # The section reaches to the next heading of the same or a higher
        # level.
        level = heading[0]
        stop = len(lines)
        for other in range(index + 1, len(headings)):
            if headings[other] is not None and headings[other][0] <= level:
                stop = other
                break
        options = set()
        for line in lines[index + 1:stop]:
            _tokens, invocations_here = _line_invocations(line)
            spans = [span for _sub, _options, span in invocations_here]
            for match in OPTION_RE.finditer(line):
                if any(start <= match.start() < end for start, end in spans):
                    continue
                options.add('--' + match.group('name'))
        results.append((command, options))
    return results


def links(text):
    """Every link target of a Markdown file.

    Inline links and link reference definitions are both read.
    """
    targets = []
    for match in INLINE_LINK_RE.finditer(text):
        targets.append(match.group('target'))
    for match in REFERENCE_DEF_RE.finditer(text):
        targets.append(match.group('target'))
    return targets


def is_external(target):
    """Whether a link target points outside the repository."""
    return bool(EXTERNAL_SCHEME_RE.match(target)) or target.startswith('//')


def slugify(heading):
    """The anchor GitHub generates for a heading."""
    text = re.sub(r'`([^`]*)`', r'\1', heading)
    text = re.sub(r'\*\*([^*]*)\*\*', r'\1', text)
    text = re.sub(r'\*([^*]*)\*', r'\1', text)
    text = text.strip().lower()
    text = re.sub(r'[^\w\- ]', '', text, flags=re.UNICODE)
    return re.sub(r'\s+', '-', text)


def anchors_of(text):
    """The anchors a Markdown file offers."""
    anchors = set()
    seen = {}
    for _level, title in _headings(text):
        slug = slugify(title)
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchors.add(slug if count == 0 else f'{slug}-{count}')
    return anchors
