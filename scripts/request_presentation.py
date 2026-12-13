"""Display-only YAML shared by resource issues and authorization PRs."""
import re
import sys

import yaml


class ContractDumper(yaml.SafeDumper):
    """Keep natural paragraphs without folding or changing string values."""


def string_scalar(dumper,value):
    # YAML normalizes a literal NEL to space/LF. Double quotes make PyYAML
    # escape it as \N while leaving ordinary Portuguese Unicode readable.
    style='"' if '\x85' in value else ('|' if '\n' in value else None)
    return dumper.represent_scalar('tag:yaml.org,2002:str',value,
                                   style=style)


ContractDumper.add_representer(str,string_scalar)


def yaml_block(value):
    text=yaml.dump(value,Dumper=ContractDumper,sort_keys=True,
                   allow_unicode=True,width=sys.maxsize)
    # Contract text is untrusted. No run inside it can terminate this fence;
    # mentions, HTML, slash commands and forged markers remain literal code.
    fence='`'*max(3,1+max((len(run) for run in re.findall(r'`+',text)),default=0))
    return fence+'yaml\n'+text+fence+'\n'


def read_yaml_block(text):
    opening=re.match(r'(`{3,})yaml\n',text)
    if not opening or not text.endswith('\n'+opening[1]+'\n'):
        raise ValueError('Expected complete fenced YAML contract')
    return text[opening.end():-len(opening[1])-1]
