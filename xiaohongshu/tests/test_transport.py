import json
import subprocess
import unittest
from unittest.mock import patch

from harvest.bridge_client import BridgeClient


class BridgeEncodingTests(unittest.TestCase):
    def test_unicode_javascript_and_newlines_survive_legacy_windows_stdin(self):
        expression='(() => {\n// 中文注释\nconst cid = "回复对象";\nreturn cid;\n})()'
        def run(argv, **kwargs):
            wire=kwargs['input'].encode(kwargs['encoding'])
            decoded=json.loads(wire.decode('cp936'))
            self.assertEqual(decoded['params']['expression'],expression)
            return subprocess.CompletedProcess(argv,0,json.dumps({'ok':True,'data':{'result':'回复对象'}}),'')
        with patch('harvest.bridge_client.subprocess.run',side_effect=run):
            reply=BridgeClient().call(2,'eval',{'expression':expression})
        self.assertEqual(reply.data['result'],'回复对象')
