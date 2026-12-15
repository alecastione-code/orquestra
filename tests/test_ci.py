import os
import unittest


class TestWorkflowCI(unittest.TestCase):
    def test_workflow_roda_suite(self):
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        caminho = os.path.join(raiz, ".github", "workflows", "testes.yml")
        with open(caminho, encoding="utf-8") as f:
            workflow = f.read()
        self.assertIn("unittest discover -s tests -v", workflow)
