import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import generator  # noqa: E402

CLASSES = {
    "ApiClient": {"com.demo.framework.client.ApiClient"},
    "TestContext": {"com.demo.framework.context.TestContext"},
    "AuthStepDef": {"com.demo.framework.stepdefinitions.auth.AuthStepDef"},
    "Helper": {"com.demo.framework.a.Helper", "com.demo.framework.b.Helper"},
}
PKG = "com.demo.framework.stepdefinitions.auth"
EXISTING = ["import com.demo.framework.context.TestContext;"]


def resolve(imports, methods=""):
    # base_package points at the step definitions only; the project root must come from the source tree
    with mock.patch.object(generator.config, "base_package", return_value="com.demo.framework.stepdefinitions"):
        return generator.resolve_project_imports(imports, methods, EXISTING, PKG, CLASSES)


class ResolveProjectImportsTests(unittest.TestCase):
    def test_wrong_package_is_corrected(self):
        self.assertEqual(resolve(["import com.demo.framework.api.ApiClient;"], "ApiClient c;"),
                         ["import com.demo.framework.client.ApiClient;"])

    def test_unknown_or_ambiguous_project_class_is_dropped(self):
        self.assertEqual(resolve(["import com.demo.framework.x.Missing;",
                                  "import com.demo.framework.x.Helper;"]), [])

    def test_valid_and_third_party_imports_are_kept(self):
        imports = ["import com.demo.framework.client.ApiClient;", "import java.util.List;"]
        self.assertEqual(resolve(imports), imports)

    def test_missing_project_import_is_added_but_not_from_string_literals(self):
        self.assertEqual(resolve([], 'ApiClient c = x; log("AuthStepDef TestContext");'),
                         ["import com.demo.framework.client.ApiClient;"])


if __name__ == "__main__":
    unittest.main()
