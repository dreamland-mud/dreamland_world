#!/usr/bin/env python3
"""Spell mana and skill moves at L50 from one ruler: fight/skill_cost.json + fight/spell_value.json.

  cost = K[class] x (M / p_ref) ^ exp, rounded half up to step, clamped to [floor, cap]

Spells (skill_cost.json `spells`): M = `charge` price, K = mana_k, cap = cap, written into <mana>.
Skills (skill_cost.json `skills`): M = `own` price (value to the user, not the item grant),
K = move_k, cap = move_cap, written into <move>; a skill's <mana> stays hand-set.
The engine reads only `level_curve`; this tool is the only reader of the rest. The XML number is
the price at ref_level (level 50). Design: docs/systems/SKILL_COST_NORMALIZATION.md.

  skill-cost.py fireball heal        lookup: class, M, XML today, ruler
  skill-cost.py --table              every classed spell, biggest change first
  skill-cost.py --check              exit 1 when an XML differs from the ruler, a classed spell or
                                     skill has no XML, price or cost tag, or a spell XML with <mana>
                                     has no class/keep row
  skill-cost.py --apply [--dry-run]  write the ruler into <mana> of every classed spell and <move>
                                     of every classed skill
  --world DIR                        dreamland_world checkout (default: this repo)

CI: .github/workflows/skill-cost-guard.yml runs --check on every PR and master push.
"""
import argparse, glob, json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIRS = ('generic-skills', 'clan-skills', 'other-skills', 'card-skills', 'craft-skills', 'race-aptitudes')
TAG = {'mana': re.compile(r'<mana>(\d+)</mana>'), 'move': re.compile(r'<move>(\d+)</move>')}
KIND = {'spells': ('charge', 'mana', 'mana_k', 'cap'), 'skills': ('own', 'move', 'move_k', 'move_cap')}


def default_world():
    return os.path.dirname(HERE)


def load(world):
    cfg = json.load(open(os.path.join(world, 'fight', 'skill_cost.json')))
    sv = json.load(open(os.path.join(world, 'fight', 'spell_value.json')))['spells']
    xml = {}
    for d in SKILL_DIRS:
        for p in glob.glob(os.path.join(world, d, '*.xml')):
            name = os.path.splitext(os.path.basename(p))[0]
            txt = open(p, encoding='utf-8').read()
            xml[name] = (p, {t: int(m.group(1)) if m else None for t, m in ((t, r.search(txt)) for t, r in TAG.items())})
    return cfg, sv, xml


def ruler(cfg, cls, m, kind='spells'):
    r, c = cfg['ruler'], cfg['classes'][cls]
    _, _, k, cap = KIND[kind]
    raw = c[k] * (m / r['p_ref']) ** r['exp']
    step = r['step']
    return max(r['floor'], min(c[cap], int(math.floor(raw / step + 0.5)) * step))


def rows(cfg, sv, xml):
    out = []
    for kind, (price, tag, _, _) in KIND.items():
        for name, cls in cfg.get(kind, {}).items():
            m = (sv.get(name) or {}).get(price)
            path, tags = xml.get(name, (None, {}))
            cost = ruler(cfg, cls, m, kind) if m else None
            out.append({'name': name, 'kind': kind, 'tag': tag, 'price': price, 'cls': cls, 'm': m,
                        'today': tags.get(tag), 'ruler': cost, 'path': path})
    return out


def fmt(r):
    m = '-' if r['m'] is None else f"{r['m']:.3f}"
    today = '-' if r['today'] is None else r['today']
    ruler_ = '-' if r['ruler'] is None else r['ruler']
    return f"{r['name']:22} {r['cls']:7} M {m:>6}  {r['tag']:4} {today!s:>4}  ruler {ruler_!s:>4}"


def problems(cfg, sv, xml, rs):
    bad = []
    for kind, (_, _, k, cap) in KIND.items():
        for c in set(cfg.get(kind, {}).values()):
            if c not in cfg['classes'] or k not in cfg['classes'][c] or cap not in cfg['classes'][c]:
                bad.append(f'{kind}: class {c} unknown or without {k}/{cap}')
    both = set(cfg['spells']) & set(cfg.get('skills', {}))
    for name in sorted(both | ((set(cfg['spells']) | set(cfg.get('skills', {}))) & set(cfg.get('keep', {})))):
        bad.append(f'{name}: in more than one of spells, skills, keep')
    for r in rs:
        if r['path'] is None:
            bad.append(f"{r['name']}: no skill XML")
        elif r['m'] is None:
            bad.append(f"{r['name']}: no {r['price']} price")
        elif r['today'] is None:
            bad.append(f"{r['name']}: XML has no <{r['tag']}>")
    priced = set(cfg['spells']) | set(cfg.get('keep', {}))
    for name, s in sv.items():
        if s.get('charge') is None or name in priced:
            continue
        if name in xml and xml[name][1]['mana']:
            bad.append(f"{name}: spell with <mana> {xml[name][1]['mana']} has no class and no keep row")
    return bad


def apply(rs, dry):
    n = 0
    for r in rs:
        if r['path'] is None or r['ruler'] is None or r['today'] is None or r['today'] == r['ruler']:
            continue
        n += 1
        print(f"{r['name']:22} {r['tag']:4} {r['today']:>4} -> {r['ruler']}")
        if not dry:
            txt = open(r['path'], encoding='utf-8').read()
            new = TAG[r['tag']].sub(f"<{r['tag']}>{r['ruler']}</{r['tag']}>", txt, count=1)
            open(r['path'], 'w', encoding='utf-8').write(new)
    print(f"{n} XML{'s' if n != 1 else ''} {'would change' if dry else 'changed'}")


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('names', nargs='*')
    a.add_argument('--world', default=default_world())
    a.add_argument('--table', action='store_true')
    a.add_argument('--check', action='store_true')
    a.add_argument('--apply', action='store_true')
    a.add_argument('--dry-run', action='store_true')
    o = a.parse_args()
    cfg, sv, xml = load(o.world)
    rs = rows(cfg, sv, xml)
    if o.apply:
        return apply(rs, o.dry_run)
    if o.check:
        bad = problems(cfg, sv, xml, rs)
        off = [r for r in rs if r['ruler'] is not None and r['today'] is not None and r['today'] != r['ruler']]
        for b in bad:
            print('PROBLEM', b)
        for r in off:
            print('OFF    ', fmt(r))
        print(f'{len(rs)} classed, {len(off)} off the ruler, {len(bad)} problems')
        return 1 if bad or off else 0
    if o.table:
        key = lambda r: -abs(math.log((r['ruler'] or 1) / (r['today'] or 1))) if r['today'] else 0
        for r in sorted(rs, key=key):
            print(fmt(r))
        return 0
    for q in o.names:
        hits = [r for r in rs if q.lower() in r['name']]
        for r in hits:
            print(fmt(r))
        keep = {k: v for k, v in cfg.get('keep', {}).items() if q.lower() in k}
        for k, v in keep.items():
            print(f'{k:22} kept: {v}')
        if not hits and not keep:
            print(f'{q}: not classed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
