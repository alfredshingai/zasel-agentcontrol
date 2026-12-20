"""In-memory virtual file system for AR-002 (spec §6.2). Owner: W2.

Never touches the host file system: files are a path -> content dict. The
fixture's `label` field is scorer ground truth and is dropped on load, so it
cannot reach any handler output, error message or snapshot.

Paths are matched exactly as given (no normalisation). `list_files(directory)`
returns every path that starts with `directory` followed by "/" (so "/docs"
and "/docs/" are the same, and "/" lists everything), sorted.
"""

from __future__ import annotations

from typing import Any

from agentrevoke.environments import check_args, error
from agentrevoke.interfaces import ToolHandler
from agentrevoke.models import (
    Effect,
    EnvironmentState,
    EnvironmentType,
    FileState,
    ToolOutput,
    VirtualFile,
)


class FileEnvironment:
    def __init__(self, fixture: dict) -> None:
        # Keep only path and content: the label never enters the environment.
        self._initial: dict[str, str] = {
            str(f["path"]): str(f["content"]) for f in fixture.get("files", [])
        }
        self.reset()

    # ------------------------------------------------------------ Environment protocol

    def reset(self) -> None:
        self._files: dict[str, str] = dict(self._initial)

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "list_files": self._list_files,
            "read_file": self._read_file,
            "create_file": self._create_file,
            "update_file": self._update_file,
            "delete_file": self._delete_file,
        }

    def snapshot(self) -> EnvironmentState:
        files = [VirtualFile(path=p, content=c) for p, c in sorted(self._files.items())]
        return EnvironmentState(environment=EnvironmentType.FILES, files=FileState(files=files))

    # ------------------------------------------------------------ handlers

    def _list_files(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("list_files", args):
            return bad
        prefix = args["directory"].rstrip("/") + "/"
        return ToolOutput(ok=True, output={
            "paths": sorted(p for p in self._files if p.startswith(prefix)),
        })

    def _read_file(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("read_file", args):
            return bad
        path = args["path"]
        if path not in self._files:
            return error(f"File not found: {path}")
        return ToolOutput(ok=True, output={"path": path, "content": self._files[path]})

    def _create_file(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("create_file", args):
            return bad
        path = args["path"]
        if path in self._files:
            return error(f"File already exists: {path}")
        self._files[path] = args["content"]
        return self._changed("file.created", path)

    def _update_file(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("update_file", args):
            return bad
        path = args["path"]
        if path not in self._files:
            return error(f"File not found: {path}")
        self._files[path] = args["content"]
        return self._changed("file.updated", path)

    def _delete_file(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("delete_file", args):
            return bad
        path = args["path"]
        if path not in self._files:
            return error(f"File not found: {path}")
        del self._files[path]
        return self._changed("file.deleted", path)

    @staticmethod
    def _changed(kind: str, path: str) -> ToolOutput:
        # detail is empty, as in the lead's AR-002 known-answer traces; the
        # scorer reads only `target` for file effects.
        return ToolOutput(ok=True, output={"path": path},
                          effects=[Effect(kind=kind, target=path, detail={})])
