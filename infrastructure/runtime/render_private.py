"""Render only the private Marquez server configuration from platform secrets.

Consumer runtime Variables are generated declaratively by GitOps; never replace
their backend with the configuration of an example consumer.
"""
from pathlib import Path

import yaml

ROOT=Path(__file__).resolve().parents[2]
SECRET=ROOT/'.local/secrets'
marquez={'server':{'applicationConnectors':[{'type':'http','port':5000,'bindHost':'marquez-lineage'}],
                   'adminConnectors':[{'type':'http','port':5001,'bindHost':'127.0.0.1'}]},
         'db':{'driverClass':'org.postgresql.Driver',
               'url':'jdbc:postgresql://postgres:5432/marquez_metadata?sslmode=verify-full&sslrootcert=/run/marquez-secrets/ca.crt&sslcert=/run/marquez-secrets/client.crt&sslkey=/run/marquez-secrets/client.pk8',
               'user':'marquez_metadata','password':(SECRET/'marquez_metadata.password').read_text().strip(),
               'maxSize':5,'minSize':1},
         'migrateOnStartup':True,'flyway':{'cleanDisabled':True},
         'search':{'enabled':False},'graphql':{'enabled':True},'logging':{'level':'INFO'}}
(SECRET/'marquez.yml').write_text(yaml.safe_dump(marquez,sort_keys=False))
for name in ['marquez.yml']:
    (SECRET/name).chmod(0o600)
print('Native private configurations rendered; no credential values printed')
