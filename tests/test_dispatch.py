import json
import os
import unittest
from unittest.mock import patch, MagicMock
from selfreview.dispatch import launch_gajae

class DispatchTests(unittest.TestCase):
    def test_api_key_header(self):
        spec={"url":"http://gajae:3001","project_path":"/workspace/gajae","project":"gajae"}
        with patch.dict(os.environ,{"QA_GAJAE_API_KEY":"fixture-only"}), patch("selfreview.dispatch.build_opener") as opener:
            response=opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value=json.dumps({"jobId":"job1"}).encode()
            result=launch_gajae(spec,"repair1")
            req=opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header("X-api-key"),"fixture-only")
            self.assertEqual(req.full_url,"http://gajae:3001/api/gjc/jobs")
            self.assertEqual(result["job_id"],"job1")
            self.assertNotIn("fixture-only",req.data.decode())
    def test_requires_key(self):
        with patch.dict(os.environ,{"QA_GAJAE_API_KEY":""}):
            with self.assertRaises(ValueError):
                launch_gajae({"url":"http://gajae:3001"},"repair1")
