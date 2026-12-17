"""Security data is not an executable filesystem/import reference."""
import ast
import unittest
from pathlib import Path

from validation.standard import check_references, repository_siblings


class ReferencePathTests(unittest.TestCase):
    def check(self, code, location='scripts/source.py'):
        check_references(ast.parse(code),Path(location),{'other'})

    def test_postgresql_requests_data_does_not_shadow_external_requests(self):
        entries = [
            ('requests/pdkp/database.json', True),
            ('requests/dev/pdkp/database.json', True),
            ('requests/prd/pdkp/database.json', True),
        ]
        siblings = repository_siblings(['airflow', 'requests', 'other'], entries)
        check_references(ast.parse('import requests'), Path('scripts/example.py'), siblings)
        with self.assertRaisesRegex(ValueError, 'Repository sibling import'):
            check_references(ast.parse('import other'), Path('scripts/example.py'), siblings)

    def test_requests_sibling_with_code_or_nonregular_entry_is_rejected(self):
        cases = [
            (['requests'], []),
            (['requests'], [('requests/pdkp/library.py', True)]),
            (['requests'], [('requests/pdkp/database.json', False)]),
            (['requests'], [('requests/stage/pdkp/database.json', True)]),
            (['requests'], [('requests/prd/pdkp/library.py', True)]),
            (['requests'], [('requests/prd/pdkp/database.json', False)]),
            (['requests'], [('requests/prd/pdkp/nested/database.json', True)]),
            (['requests'], [('requests/prd/../database.json', True)]),
            (['requests', 'requests.py'], [('requests/pdkp/database.json', True)]),
        ]
        for names, entries in cases:
            with self.subTest(names=names, entries=entries):
                siblings = repository_siblings(names, entries)
                with self.assertRaisesRegex(ValueError, 'Repository sibling import'):
                    check_references(ast.parse('import requests'), Path('scripts/example.py'), siblings)

    def test_security_validation_and_negative_inputs_are_data(self):
        samples=[
            'from pathlib import PurePosixPath\nif ".." in PurePosixPath(member).parts: raise ValueError()',
            'from pathlib import PurePosixPath\nif ".." in PurePosixPath(target).parts: reject()',
            'invalid = {"remote_path":"../../secret", "original_name":"../secret.json"}\nvalidate(invalid)',
            'for freeze in ("", "../prod", None):\n    reject_identity(freeze)',
            'entries = [{"Path":"../secret"}]; verify_listing(entries)',
            'reader.manifests("../2026/12")',
            'for kw in ({"target":"../secret.xml"},):\n    validate_workbook(**kw)',
            'good.replace("manifests/", "../")',
            'from pathlib import Path\nPath("fixture.txt").write_text("../payload")',
        ]
        for code in samples:
            with self.subTest(code=code):
                # Identical handling for application code and tests: no bypass.
                self.check(code)
                self.check(code,'tests/unit/test_security.py')

    def test_actual_filesystem_and_import_search_references_are_rejected(self):
        samples=[
            'open("../../other/data")',
            'open(file="../secret")',
            'read=open\nread("../secret")',
            'from pathlib import Path\np=Path("safe")\np.rename("../secret")',
            'from pathlib import Path\nPath("../secret").read_bytes()',
            'from pathlib import Path as P\nP("../../secret")',
            'import pathlib as paths\npaths.Path("../secret")',
            'import os as system\nsystem.open("../secret",0)',
            'import os.path as paths\nopen(paths.join("..","secret"))',
            'name = "../secret"\nopen(name)',
            'def read():\n    name="../secret"\n    open(name)',
            'import io\nio.open("..\\\\secret")',
            'import sys\nsys.path.insert(0,"../other")',
            'import sys as system\nsystem.path.extend(["../other"])',
            'import sys\nsys.path[:0] = ["../other"]',
            'import shutil\nshutil.copy("safe", "../other")',
            'from pathlib import Path\nPath("safe").rename("../other")',
        ]
        for code in samples:
            with self.subTest(code=code),self.assertRaisesRegex(ValueError,'Parent traversal'):
                self.check(code)

    def test_parameters_shadow_lexical_test_constants(self):
        self.check('path="../fixture"\ndef load(path):\n    return open(path)')

    def test_existing_source_boundaries_are_preserved(self):
        for code in ['from other import module','import other.lib',
                     'from ... import module','__import__(name)',
                     'from importlib import import_module as resolve\nresolve(name)']:
            with self.subTest(code=code),self.assertRaises(ValueError):
                self.check(code)
