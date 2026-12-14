"""Apply native nftables in one worker netns with an ephemeral NET_ADMIN container.

This never uses host networking, host mounts, a Docker socket inside containers,
privileged mode, consumer commands, or a persistent network-policy service.
"""
import hashlib
import ipaddress
import json
import re
import subprocess


def rules(tcp_endpoints):
    def address(host):
        value=ipaddress.IPv4Network(host,strict=True)
        return str(value.network_address) if value.prefixlen==32 else str(value)
    endpoints=sorted({(address(host),int(port)) for host,port in tcp_endpoints})
    if any(not 1<=port<=65535 for _,port in endpoints):raise ValueError('Invalid endpoint port')
    values=', '.join(host+' . '+str(port) for host,port in endpoints)
    return '''destroy table inet data_platform
 table inet data_platform {
  set allowed_tcp { type ipv4_addr . inet_service; flags interval; elements = { '''+values+''' }; }
  chain output {
   type filter hook output priority 0; policy drop;
   oifname "lo" accept
   ct state established,related accept
   ip daddr . tcp dport @allowed_tcp accept
  }
 }
'''


def nft(container_id,control_image,arguments,stdin=None):
    if not re.fullmatch('[a-f0-9]{64}',container_id):raise ValueError('Immutable target container ID required')
    if not re.fullmatch('sha256:[a-f0-9]{64}',control_image):raise ValueError('Immutable control image required')
    command=['docker','run','--rm','--network','container:'+container_id,'--cap-drop','ALL',
        '--cap-add','NET_ADMIN','--security-opt','no-new-privileges','--read-only',
        '--tmpfs','/tmp:rw,size=16m','--memory','64m','--cpus','0.25','--pids-limit','32','-i',control_image,*arguments]
    result=subprocess.run(command,input=stdin,text=True,capture_output=True,check=False,timeout=30)
    if result.returncode:raise RuntimeError('Native worker network policy failed: '+result.stderr[:1000])
    return result.stdout


def apply(container_id,control_image,endpoints):
    desired=rules(endpoints)
    nft(container_id,control_image,['--check','--file','-'],desired)
    nft(container_id,control_image,['--file','-'],desired)
    observed=json.loads(nft(container_id,control_image,['--json','list','table','inet','data_platform']))
    chains = [item['chain'] for item in observed['nftables'] if 'chain' in item]
    expected = {'family':'inet','table':'data_platform','name':'output','hook':'output','type':'filter','policy':'drop'}
    if len(chains)!=1 or not expected.items() <= chains[0].items():
        raise RuntimeError('Native ACL did not enforce default drop')
    return {'container_id':container_id,'configuration_sha256':hashlib.sha256(desired.encode()).hexdigest(),
            'endpoints':[{'host':host,'port':port} for host,port in sorted(endpoints)],'default_policy':'drop'}
