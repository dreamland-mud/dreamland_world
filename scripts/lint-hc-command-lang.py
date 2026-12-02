#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lint-hc-command-lang.py -- flag {hc<command> ...{x} clickable links whose command
word does not resolve to a command.

A {hc} link is sent to the server verbatim when the player clicks it. Command::matches
(plug-ins/command/command.cpp) tries the names and aliases of EVERY language, so:

    NOT-A-COMMAND  the first token is no command in any language -> the click prints
                   "Что?" or runs something else. A real bug; the exit code counts these.
    WRONG-LANG     the command belongs to another language only. The click still works;
                   it just reads odd ({hcсказать так{x}). Cosmetic, reported as a warning.

Command vocabulary is read from:
    commands/**/*.xml   <name l=..> and <aliases l=..>
    *-skills/*.xml      the <command> block of a skill command (file stem = EN name)
    socials/*.xml                       <rusName>, <uaName>, EN = file stem
    prio/commands_*.json

Abbreviations resolve by prefix (as the interpreter does), so "к" is accepted for
"колдовать" and the report names what it resolves to.

Usage:
    dreamland_world/scripts/lint-hc-command-lang.py                    # lint the whole catalog
    dreamland_world/scripts/lint-hc-command-lang.py areas4.json ...    # only these shards
    dreamland_world/scripts/lint-hc-command-lang.py --vocab            # dump the resolved vocabulary
"""
import glob
import json
import os
import re
import sys
from collections import defaultdict

WORLD = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
CATALOG = os.path.join(WORLD, 'config', 'translations')

HC = re.compile(r'\{hc(.*?)\{x')
# {hc'<command>'<label>{x -- the web client sends <command> only when it fits
# SAFE_HC_COMMANDS; any other quoted <command> is dropped and the label is sent.
HC_QUOTED = re.compile(r"^'([^']*)'")
# Mirror of SAFE_HC_COMMANDS in mudjs src/manip.js (branch dreamland), the one
# copy the lints read (dreamland_tools lint-hc-lang.py loads it from here):
# a new link shape goes into manip.js and here.
SAFE_HC_COMMANDS = [re.compile(p, f) for p, f in (
    (r'path [0-9]{1,7}', 0),
    (r'vault (\*[a-z0-9]{1,20} )?(get [0-9]{1,5}|filter [a-z_]{1,20}( [0-9]{1,6})?|list [0-9]{1,6})',
     re.I | re.A),
    (r'vault (\*[a-z0-9]{1,20} )?find [\w.-]{1,30} [0-9]{1,6}', re.I),
    (r'account switch [A-Za-z]{1,20}', 0),
    (r'craft (show )?[0-9]{1,7}', 0),
    (r'craft filter [a-z]{1,12}', 0),
)]
# a format placeholder in a source string stands for a runtime value
PLACEHOLDER = re.compile(r'%(?:[0-9]+\$)?[-+ #0-9.]*([A-Za-z])')
# Catalog sections whose {hc} links answer a nanny prompt, not the interpreter.
NON_INTERPRETER_KEYS = ('newbie/nanny',)
# {lE<english>{lR<russian>{lU<ukrainian> -- per-viewer-language literal switch
LANGSEG = re.compile(r'\{l([eruERU])')
LANGS = ('en', 'ru', 'ua')
LANG_MARKER = {'en': 'e', 'ru': 'r', 'ua': 'u'}


def load_vocab():
    """({lang: {name: source}}, {source: langs-that-name-it}) for every command word."""
    vocab = {l: {} for l in LANGS}
    cmd_langs = {}

    for path in glob.glob(os.path.join(WORLD, 'commands', '**', '*.xml'), recursive=True):
        txt = open(path, encoding='utf-8', errors='replace').read()
        base = os.path.basename(path)
        for tag in ('name', 'aliases', 'alias'):
            for lang, val in re.findall(rf'<{tag}\s+l="(en|ru|ua)">([^<]*)</{tag}>', txt):
                if tag == 'name' and val.split():
                    cmd_langs.setdefault(base, set()).add(lang)
                for word in val.split():
                    vocab[lang].setdefault(word.lower(), base)

    # skill commands (shapeshift, squire, ...) live in the skill profiles
    for path in glob.glob(os.path.join(WORLD, '*-skills', '*.xml')):
        txt = open(path, encoding='utf-8', errors='replace').read()
        m = re.search(r'<command\b[^>]*>(.*?)</command>', txt, re.S)
        if not m:
            continue
        base = os.path.basename(path)
        cmd_langs.setdefault(base, set()).add('en')
        vocab['en'].setdefault(base[:-4].split()[0].lower(), base)
        for tag in ('name', 'aliases'):
            for lang, val in re.findall(rf'<{tag}\s+l="(en|ru|ua)">([^<]*)</{tag}>', m.group(1)):
                if tag == 'name' and val.split():
                    cmd_langs[base].add(lang)
                for word in val.split():
                    vocab[lang].setdefault(word.lower(), base)

    # note channels (qnote, note, ...) live outside commands/
    for path in glob.glob(os.path.join(WORLD, 'notes', '*.xml')):
        txt = open(path, encoding='utf-8', errors='replace').read()
        base = os.path.basename(path)
        for tag in ('name', 'aliases'):
            for lang, val in re.findall(rf'<{tag}\s+l="(en|ru|ua)">([^<]*)</{tag}>', txt):
                if tag == 'name' and val.split():
                    cmd_langs.setdefault(base, set()).add(lang)
                for word in val.split():
                    vocab[lang].setdefault(word.lower(), base)

    for path in glob.glob(os.path.join(WORLD, 'socials', '*.xml')):
        txt = open(path, encoding='utf-8', errors='replace').read()
        base = os.path.basename(path)
        vocab['en'].setdefault(base[:-4].lower(), base)
        cmd_langs.setdefault(base, set()).update(LANGS)
        for tag, lang in (('rusName', 'ru'), ('uaName', 'ua')):
            m = re.search(rf'<{tag}>([^<]*)</{tag}>', txt)
            if m and m.group(1).strip():
                vocab[lang].setdefault(m.group(1).strip().lower(), base)

    for lang in LANGS:
        p = os.path.join(WORLD, 'prio', f'commands_{lang}.json')
        if not os.path.exists(p):
            continue
        for word in re.findall(r'"([^"]+)"', open(p, encoding='utf-8').read()):
            vocab[lang].setdefault(word.lower(), f'prio/commands_{lang}.json')

    return vocab, cmd_langs


def resolve(token, lang, vocab):
    """Return (ok, what_it_resolves_to). Exact hit first, then prefix, as the parser does."""
    t = token.lower()
    if t in vocab[lang]:
        return True, t
    hits = [w for w in vocab[lang] if w.startswith(t)]
    if hits:
        return True, min(hits, key=len)
    return False, None


def pick_lang(link, lang):
    """Collapse a {lE..{lR..{lU..} switch down to the segment this language sees.
    A UA viewer with no {lU segment falls back to {lR (mudtags.cpp)."""
    parts = LANGSEG.split(link)
    if len(parts) == 1:
        return link
    want = LANG_MARKER[lang]
    if lang == 'ua' and not any(parts[i].lower() == 'u' for i in range(1, len(parts) - 1, 2)):
        want = 'r'
    out = parts[0]
    for i in range(1, len(parts) - 1, 2):
        if parts[i].lower() == want:
            out += parts[i + 1]
    return out


def hc_safe(cmd):
    """Would the web client send this quoted command? %d stands for a number,
    any other placeholder for a word."""
    sample = PLACEHOLDER.sub(lambda m: '1' if m.group(1) in 'di' else 'a', cmd)
    return any(p.fullmatch(sample) for p in SAFE_HC_COMMANDS)


def strip_codes(body):
    body = body.strip()
    while len(body) > 1 and body[0] == '{':
        body = body[2:].strip()
    return body


def first_token(link, lang):
    """First word of what a {hc} link sends, after language switches and colour codes."""
    body = strip_codes(pick_lang(link, lang))
    # {hc'<cmd>'label{x: a safe <cmd> is English by design and the reader
    # sees only the label, nothing to check (None). Otherwise the label is
    # what gets sent.
    m = HC_QUOTED.match(body)
    if m:
        if hc_safe(m.group(1)):
            return None
        body = strip_codes(body[m.end():])
    return body.split()[0] if body.split() else ''


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    vocab, cmd_langs = load_vocab()

    if '--vocab' in sys.argv:
        for lang in LANGS:
            print(f'{lang}: {len(vocab[lang])} words')
        return 0

    shards = args or sorted(os.listdir(CATALOG))
    findings = []
    for fn in shards:
        if not fn.endswith('.json'):
            continue
        data = json.load(open(os.path.join(CATALOG, fn), encoding='utf-8'))
        for key, entries in data.items():
            if key.startswith(NON_INTERPRETER_KEYS):
                continue
            for ru, v in entries.items():
                if not isinstance(v, dict):
                    continue
                for lang in LANGS:
                    val = ru if lang == 'ru' else (v.get(lang) or '')
                    if not val:
                        continue
                    for link in HC.findall(val):
                        tok = first_token(link, lang)
                        if tok is None or tok.startswith('%'):
                            continue
                        if not tok:
                            findings.append(('NO-FORM', fn, key, lang, tok, link.strip()))
                            continue
                        if resolve(tok, lang, vocab)[0]:
                            continue
                        other = [l for l in LANGS if l != lang and resolve(tok, l, vocab)[0]]
                        if not other:
                            findings.append(('NOT-A-COMMAND', fn, key, lang, tok, link.strip()))
                            continue
                        # A command registered in one language only (most immortal
                        # commands) is typed the same way whatever the player speaks.
                        src = vocab[other[0]].get(resolve(tok, other[0], vocab)[1])
                        if src and lang not in cmd_langs.get(src, set()):
                            continue
                        findings.append((f'WRONG-LANG(is {"/".join(other)})',
                                         fn, key, lang, tok, link.strip()))

    counts = defaultdict(int)
    for f in findings:
        counts[f[0].split('(')[0]] += 1
    dead = counts['NOT-A-COMMAND'] + counts['NO-FORM']
    print(f'{dead} dead {{hc}} links, {counts["WRONG-LANG"]} cosmetic  ' +
          '  '.join(f'{k}={v}' for k, v in sorted(counts.items())))
    print('  NOT-A-COMMAND= no command in any language; needs a speech verb or the real command')
    print('  NO-FORM      = {lE/{lR/{lU switch leaves this language an empty link')
    print('  WRONG-LANG   = works (commands match across languages) but reads in the wrong language')
    print()
    for cls, fn, key, lang, tok, link in sorted(findings):
        print(f'[{lang}] {cls}  {fn} :: {key}')
        print(f'      {{hc{link}{{x   -- first token {tok!r}')
    return 1 if dead else 0


if __name__ == '__main__':
    sys.exit(main())
