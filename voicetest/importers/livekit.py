"""LiveKit Python agent file importer."""

import ast
import hashlib
from pathlib import Path
from typing import Any
from typing import cast

from voicetest.importers.base import ImporterInfo
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.storage.linked_file import python_modules


def _base_names(class_def: ast.ClassDef) -> list[str]:
    names: list[str] = []
    for base in class_def.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
    return names


def _node_id(class_name: str) -> str:
    return class_name[6:] if class_name.startswith("Agent_") else class_name


class _Sources:
    def __init__(self, modules: dict[str, str]):
        self.modules = modules
        self.trees: dict[str, ast.Module] = {}
        for name, code in modules.items():
            try:
                self.trees[name] = ast.parse(code)
            except SyntaxError as error:
                raise ValueError(
                    f"{name}: invalid Python ({error.msg}, line {error.lineno})"
                ) from None
        self.classes: dict[str, tuple[str, ast.ClassDef]] = {}
        self.constants: dict[str, dict[str, str]] = {}
        for name, tree in self.trees.items():
            self.constants[name] = {
                target.id: stmt.value.value
                for stmt in tree.body
                if isinstance(stmt, ast.Assign)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
                for target in stmt.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    self.classes.setdefault(node.name, (name, node))
        self.agent_classes = self._agent_classes()

    def _agent_classes(self) -> set[str]:
        agents: set[str] = set()
        changed = True
        while changed:
            changed = False
            for class_name, (_module, class_def) in self.classes.items():
                if class_name in agents:
                    continue
                if any(base == "Agent" or base in agents for base in _base_names(class_def)):
                    agents.add(class_name)
                    changed = True
        return agents

    def constant(self, module: str, name: str) -> str | None:
        if name in self.constants.get(module, {}):
            return self.constants[module][name]
        for constants in self.constants.values():
            if name in constants:
                return constants[name]
        return None

    def lineage(self, class_name: str) -> list[tuple[str, ast.ClassDef]]:
        chain: list[tuple[str, ast.ClassDef]] = []
        seen: set[str] = set()
        pending = [class_name]
        while pending:
            current = pending.pop(0)
            if current in seen or current not in self.agent_classes:
                continue
            seen.add(current)
            chain.append(self.classes[current])
            pending.extend(_base_names(self.classes[current][1]))
        return chain

    def instantiated(self) -> set[str]:
        names: set[str] = set()
        for tree in self.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        names.add(node.func.id)
                    elif isinstance(node.func, ast.Attribute):
                        names.add(node.func.attr)
        return names & self.agent_classes


class LiveKitImporter:
    """Import LiveKit Python agents via AST parsing, from one file or a directory of modules."""

    @property
    def source_type(self) -> str:
        return "livekit"

    def get_info(self) -> ImporterInfo:
        return ImporterInfo(
            source_type="livekit",
            description="Import LiveKit Python agents (a file, or a directory of modules)",
            file_patterns=["*.py"],
        )

    def can_import(self, path_or_config: str | Path | dict[str, Any]) -> bool:
        """Detect LiveKit agent Python files or directories."""
        if isinstance(path_or_config, dict):
            return self._can_import_dict(path_or_config)

        try:
            path = Path(path_or_config)
            if path.is_dir():
                return any(
                    self._looks_like_livekit_agent(module.read_text())
                    for module in python_modules(path).values()
                )
            if path.suffix != ".py":
                return False

            content = path.read_text()
            return self._looks_like_livekit_agent(content)
        except Exception:
            return False

    def _can_import_dict(self, config: dict[str, Any]) -> bool:
        """Check if dict looks like a LiveKit agent config."""
        if "code" in config:
            return self._looks_like_livekit_agent(config["code"])
        files = config.get("files")
        if isinstance(files, dict):
            return any(
                str(name).endswith(".py") and self._looks_like_livekit_agent(str(code))
                for name, code in cast(dict[str, Any], files).items()
            )
        return False

    def _looks_like_livekit_agent(self, content: str) -> bool:
        """Check if Python content looks like a LiveKit agent."""
        has_import = (
            "from livekit.agents import" in content
            or "from livekit import agents" in content
            or "import livekit.agents" in content
        )

        has_agent_class = "class " in content and "(Agent)" in content

        return has_import or has_agent_class

    def import_agent(self, path_or_config: str | Path | dict[str, Any]) -> AgentGraph:
        """Convert a LiveKit Python agent (file, directory, or code) to an AgentGraph."""
        return self._parse_modules(self._load_modules(path_or_config))

    def _load_modules(self, path_or_config: str | Path | dict[str, Any]) -> dict[str, str]:
        if isinstance(path_or_config, dict):
            files = path_or_config.get("files")
            if isinstance(files, dict):
                modules = {
                    str(name): str(code)
                    for name, code in sorted(cast(dict[str, Any], files).items())
                    if str(name).endswith(".py")
                }
                if not modules:
                    raise ValueError("No Python modules were provided")
                return modules
            content = path_or_config.get("code", "")
            if not content:
                raise ValueError("Dict config must contain 'code' or 'files'")
            return {"agent.py": content}
        path = Path(path_or_config)
        if path.is_dir():
            modules = {name: module.read_text() for name, module in python_modules(path).items()}
            if not modules:
                raise ValueError(f"No Python modules found in {path}")
            return modules
        return {path.name: path.read_text()}

    def _parse_agent_code(self, content: str) -> AgentGraph:
        return self._parse_modules({"agent.py": content})

    def _parse_modules(self, modules: dict[str, str]) -> AgentGraph:
        sources = _Sources(modules)
        multiple = len(modules) > 1

        subclassed = {
            base
            for class_name in sources.agent_classes
            for base in _base_names(sources.classes[class_name][1])
        }
        instantiated = sources.instantiated()
        node_classes = [
            class_name
            for module in modules
            for class_name, (owner, _class_def) in sources.classes.items()
            if owner == module
            and class_name in sources.agent_classes
            and (class_name not in subclassed or class_name in instantiated)
        ]

        ids: dict[str, str] = {}
        for class_name in node_classes:
            node_id = _node_id(class_name)
            if node_id in ids.values():
                node_id = f"{Path(sources.classes[class_name][0]).stem}.{node_id}"
            ids[class_name] = node_id

        nodes: dict[str, AgentNode] = {}
        for class_name in node_classes:
            agent_node = self._parse_agent_class(sources, class_name, ids)
            if multiple:
                agent_node.metadata["livekit_module"] = sources.classes[class_name][0]
            nodes[agent_node.id] = agent_node

        entry_node_id = next(iter(nodes), None)
        entry_class = self._entry_class(sources)
        if entry_class in ids:
            entry_node_id = ids[entry_class]

        if not nodes:
            nodes["main"] = AgentNode(
                id="main",
                state_prompt=self._inline_agent_instructions(sources)
                or "LiveKit agent (no agent classes found)",
                node_type=NodeType.CONVERSATION,
                tools=[],
                transitions=[],
                metadata={"livekit_raw": True},
            )
            entry_node_id = "main"

        digest = hashlib.sha256()
        for name, code in modules.items():
            digest.update(name.encode() + b"\0" + code.encode() + b"\0")
        source_metadata: dict[str, Any] = {
            "original_code_hash": digest.hexdigest(),
            "general_prompt": next(
                (
                    prompt
                    for tree in sources.trees.values()
                    if (prompt := self._extract_general_prompt(tree))
                ),
                "",
            ),
        }
        if multiple:
            source_metadata["livekit_modules"] = list(modules)

        return AgentGraph(
            nodes=nodes,
            entry_node_id=entry_node_id or list(nodes.keys())[0],
            source_type="livekit",
            source_metadata=source_metadata,
        )

    def _entry_class(self, sources: _Sources) -> str | None:
        for tree in sources.trees.values():
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                    and node.name == "get_entry_agent"
                ):
                    for stmt in ast.walk(node):
                        if isinstance(stmt, ast.Return) and stmt.value:
                            class_name = self._get_class_name(stmt.value)
                            if class_name:
                                return class_name
        for tree in sources.trees.values():
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "start"
                ):
                    candidates = [k.value for k in node.keywords if k.arg == "agent"] + node.args
                    for candidate in candidates:
                        class_name = self._get_class_name(candidate)
                        if class_name in sources.agent_classes:
                            return class_name
        return None

    def _inline_agent_instructions(self, sources: _Sources) -> str:
        for module, tree in sources.trees.items():
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and self._get_class_name(node) == "Agent"
                    and (
                        keyword := next((k for k in node.keywords if k.arg == "instructions"), None)
                    )
                ):
                    return self._resolve_string(sources, module, keyword.value, {})
        return ""

    def _resolve_string(
        self, sources: _Sources, module: str, node: ast.expr, attributes: dict[str, str]
    ) -> str:
        if isinstance(node, ast.Name):
            return sources.constant(module, node.id) or ""
        return self._extract_string_value(node, attributes)

    def _extract_general_prompt(self, tree: ast.Module) -> str:
        for stmt in tree.body:
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == "GENERAL_PROMPT"
            ):
                return self._extract_string_value(stmt.value)
        return ""

    def _parse_agent_class(
        self, sources: _Sources, class_name: str, ids: dict[str, str]
    ) -> AgentNode:
        """Parse an agent class, with what it inherits, into an AgentNode."""
        lineage = sources.lineage(class_name)
        constants: dict[str, Any] = {}
        for _module, class_def in reversed(lineage):
            constants.update(
                {
                    target.id: item.value.value
                    for item in class_def.body
                    if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant)
                    for target in item.targets
                    if isinstance(target, ast.Name)
                }
            )
        attributes = {name: value for name, value in constants.items() if isinstance(value, str)}

        instructions = ""
        for module, class_def in lineage:
            init = next(
                (
                    item
                    for item in class_def.body
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                    and item.name == "__init__"
                ),
                None,
            )
            if init is not None:
                instructions = self._extract_instructions(sources, module, init, attributes)
                break

        tools: list[ToolDefinition] = []
        transitions: list[Transition] = []
        seen: set[str] = set()
        for _module, class_def in lineage:
            for item in class_def.body:
                if (
                    isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                    and item.name not in seen
                    and self._is_function_tool(item)
                ):
                    seen.add(item.name)
                    tool, transition = self._parse_function_tool(item, ids)
                    if tool:
                        tools.append(tool)
                    if transition:
                        transitions.append(transition)

        return AgentNode(
            id=ids[class_name],
            state_prompt=instructions,
            instruction_type="static_text" if constants.get("static") is True else "prompt",
            node_type=NodeType.CONVERSATION,
            tools=tools,
            transitions=transitions,
            metadata={"livekit_class": class_name},
        )

    def _extract_instructions(
        self,
        sources: _Sources,
        module: str,
        init_method: ast.FunctionDef | ast.AsyncFunctionDef,
        attributes: dict[str, str],
    ) -> str:
        """Extract instructions from __init__ method's super().__init__(instructions=...)."""
        for stmt in ast.walk(init_method):
            if isinstance(stmt, ast.Call) and self._is_super_init_call(stmt):
                for keyword in stmt.keywords:
                    if keyword.arg == "instructions":
                        value = keyword.value
                        if isinstance(value, ast.Call) and value.args:
                            value = value.args[0]
                        return self._resolve_string(sources, module, value, attributes)
        return ""

    def _is_super_init_call(self, call: ast.Call) -> bool:
        """Check if call is super().__init__(...)."""
        if not (isinstance(call.func, ast.Attribute) and call.func.attr == "__init__"):
            return False
        if not isinstance(call.func.value, ast.Call):
            return False
        func = call.func.value.func
        return isinstance(func, ast.Name) and func.id == "super"

    def _extract_string_value(
        self, node: ast.expr, attributes: dict[str, str] | None = None
    ) -> str:
        """Extract string value from AST node."""
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            return (attributes or {}).get(node.attr, "")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
            return "".join(parts)
        if isinstance(node, ast.Call) and node.args:
            return self._extract_string_value(node.args[0], attributes)
        return ""

    def _is_function_tool(self, func_def: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        """Check if function has @function_tool decorator."""
        for decorator in func_def.decorator_list:
            if isinstance(decorator, ast.Name) and decorator.id == "function_tool":
                return True
            if isinstance(decorator, ast.Attribute) and decorator.attr == "function_tool":
                return True
        return False

    def _parse_function_tool(
        self, func_def: ast.FunctionDef | ast.AsyncFunctionDef, ids: dict[str, str]
    ) -> tuple[ToolDefinition | None, Transition | None]:
        """Parse a @function_tool decorated method."""
        docstring = ast.get_docstring(func_def) or ""
        target_node_id = self._returned_agent(func_def, ids)

        tool = ToolDefinition(
            name=func_def.name,
            description=docstring,
            parameters=self._extract_parameters(func_def),
            type="function_tool",
        )

        transition = None
        if target_node_id:
            condition_value = docstring or f"Route to {target_node_id}"
            transition = Transition(
                target_node_id=target_node_id,
                condition=TransitionCondition(
                    type="tool_call",
                    value=condition_value,
                ),
                description=f"Transition via {func_def.name}",
            )

        return tool, transition

    def _returned_agent(
        self, func_def: ast.FunctionDef | ast.AsyncFunctionDef, ids: dict[str, str]
    ) -> str | None:
        """Node ID of the agent a tool returns, if it returns one."""
        for stmt in ast.walk(func_def):
            if isinstance(stmt, ast.Return) and stmt.value:
                value = stmt.value
                if isinstance(value, ast.Tuple) and value.elts:
                    value = value.elts[0]
                class_name = self._get_class_name(value)
                if class_name in ids:
                    return ids[class_name]
                if class_name and class_name.startswith("Agent_"):
                    return _node_id(class_name)
        return None

    def _get_class_name(self, node: ast.expr) -> str | None:
        """Get class name from instantiation call."""
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                return node.func.id
            if isinstance(node.func, ast.Attribute):
                return node.func.attr
        return None

    def _extract_parameters(
        self, func_def: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> dict[str, Any]:
        """Extract function parameters as JSON schema."""
        params: dict[str, Any] = {
            "type": "object",
            "properties": {},
            "required": [],
        }

        for arg in func_def.args.args:
            if arg.arg in ("self", "ctx"):
                continue

            param_type = "string"
            if arg.annotation:
                param_type = self._annotation_to_type(arg.annotation)

            params["properties"][arg.arg] = {"type": param_type}
            params["required"].append(arg.arg)

        if func_def.args.defaults:
            num_defaults = len(func_def.args.defaults)
            num_args = len(func_def.args.args)
            for i in range(num_defaults):
                arg_index = num_args - num_defaults + i
                if arg_index >= 0:
                    arg_name = func_def.args.args[arg_index].arg
                    if arg_name in params["required"]:
                        params["required"].remove(arg_name)

        return params

    def _annotation_to_type(self, annotation: ast.expr) -> str:
        """Convert Python type annotation to JSON schema type."""
        if isinstance(annotation, ast.Name):
            type_map = {
                "str": "string",
                "int": "integer",
                "float": "number",
                "bool": "boolean",
                "list": "array",
                "dict": "object",
            }
            return type_map.get(annotation.id, "string")
        return "string"
