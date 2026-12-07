import ast
import pathlib

from django.test import SimpleTestCase

from bookmarks.services import tasks

PACKAGE_DIR = pathlib.Path(tasks.__file__).parent
DOMAIN_MODULES = [
    "runtime",
    "archive",
    "favicon",
    "preview",
    "metadata",
    "snapshot",
    "article",
    "purge",
]


def _top_level_names(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text())
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                names.append(node.targets[0].id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return names


class TasksPackageContractTestCase(SimpleTestCase):
    def test_facade_should_stay_small_and_logic_free(self):
        facade = pathlib.Path(tasks.__file__).read_text()
        self.assertLessEqual(len(facade.splitlines()), 120)
        tree = ast.parse(facade)
        defs = [
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
        ]
        self.assertEqual(defs, [], "门面里不允许放逻辑")

    def test_domain_modules_should_exist(self):
        for module in DOMAIN_MODULES:
            self.assertTrue((PACKAGE_DIR / f"{module}.py").is_file(), module)

    def test_every_symbol_should_be_reexported(self):
        """每个域模块的顶层符号都必须能从 tasks 上取到同一个对象。"""
        for module in DOMAIN_MODULES:
            path = PACKAGE_DIR / f"{module}.py"
            module_obj = getattr(tasks, module)
            for name in _top_level_names(path):
                if name == "logger":
                    continue
                self.assertTrue(
                    hasattr(tasks, name), f"tasks.{name} 缺失（定义在 {module}）"
                )
                self.assertIs(
                    getattr(tasks, name),
                    getattr(module_obj, name),
                    f"tasks.{name} 与 {module}.{name} 不是同一个对象",
                )

    def test_public_api_should_be_listed_in_all(self):
        public = set()
        for module in DOMAIN_MODULES:
            public.update(
                n
                for n in _top_level_names(PACKAGE_DIR / f"{module}.py")
                if not n.startswith("_") and n != "logger"
            )
        self.assertEqual(set(tasks.__all__), public)
        for name in tasks.__all__:
            self.assertTrue(hasattr(tasks, name))

    def test_tasks_should_keep_their_original_function_names(self):
        """TaskRun 与队列里认的是函数名，搬迁不能改掉它。"""
        for module in DOMAIN_MODULES:
            path = PACKAGE_DIR / f"{module}.py"
            for name in _top_level_names(path):
                getattr_module = getattr(tasks, module)
                obj = getattr(getattr_module, name)
                if hasattr(obj, "func"):
                    self.assertEqual(obj.func.__name__, name)
