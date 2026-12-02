"""Serving has no implicit SQLite database; a process names its database or has none."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from control_plane import dezk_env


class DatabaseServingTests(unittest.TestCase):
    def settings(self, **values):
        env={k:v for k,v in os.environ.items() if not k.startswith(dezk_env.prefixes('DEZK_DB_'))
             and k not in ('DEZK_DISPOSABLE_DATABASE','DEZK_SERVING')}
        env.update(DJANGO_SECRET_KEY='fixture-serving-key-'+'x'*64,**values)
        return subprocess.run([sys.executable,'-c',
            'import control_plane.settings as s; print(s.DATABASES["default"]["ENGINE"])'],
            env=env,capture_output=True,text=True,timeout=30)

    def test_serving_requires_profile_or_explicit_fixture_and_offline_stays_available(self):
        for selector in ({},{'DEZK_DB_PATH':'/retired/source.db'},
                         {'DEZK_DB_ENGINE':'postgresql'},
                         {'DEZK_DISPOSABLE_DATABASE':'true'}):
            with self.subTest(selector=selector):
                result=self.settings(DEZK_SERVING='1',**selector)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('Serving requires a configured PostgreSQL profile',result.stderr)
        for selector,engine in (({},'dummy'),({'DEZK_SERVING':'1','DEZK_DISPOSABLE_DATABASE':'1'},'dummy'),
                                ({'DEZK_SERVING':'1','DEZK_DISPOSABLE_DATABASE':'1',
                                  'DEZK_DB_PATH':'/retired/source.db'},'dummy')):
            with self.subTest(selector=selector):
                result=self.settings(**selector);self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn('django.db.backends.'+engine,result.stdout)

    def test_profile_is_selected_and_an_invalid_profile_never_falls_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);ca=root/'ca.crt';ca.write_text('explicit parsing fixture; no connection')
            ca.chmod(0o644);profile=root/'profile.json'
            value={'schema':1,'host':'127.0.0.1','port':55443,'database':'fixture','user':'fixture_app',
                   'password':'fixture-only-password-'+'x'*32,'sslrootcert':str(ca),'database_identity':str(uuid4())}
            profile.write_text(json.dumps(value));profile.chmod(0o600)
            result=self.settings(DEZK_SERVING='1',DEZK_DB_PROFILE=str(profile))
            self.assertEqual(result.returncode,0,result.stderr);self.assertIn('django.db.backends.postgresql',result.stdout)
            profile.write_text('{}')
            result=self.settings(DEZK_SERVING='1',DEZK_DB_PROFILE=str(profile),
                                 DEZK_DISPOSABLE_DATABASE='1')
            self.assertNotEqual(result.returncode,0);self.assertNotIn(value['password'],result.stderr)
