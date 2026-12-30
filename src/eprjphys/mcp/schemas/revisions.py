"""Typed requests shared by the hardware repository and transaction commands."""

from typing import Literal

from pydantic import Field, model_validator

from eprjphys.mcp.schemas.common import McpOutputModel, McpRequestModel, path_extra


class RepositoryRequest(McpRequestModel):
    repo_root: str = Field(
        min_length=1,
        description="Hardware repository directory.",
        json_schema_extra=path_extra(),
    )


class InitRequest(RepositoryRequest):
    branch: str = Field("main", min_length=1, description="Initial branch for a new repository.")


class BranchRequest(RepositoryRequest):
    action: Literal["list", "create", "switch", "delete"] = Field(
        "list", description="Manage branch references. Switching moves HEAD only."
    )
    name: str | None = Field(None, min_length=1, description="Branch for create, switch or delete.")
    start_ref: str | None = Field(
        None, min_length=1, description="Creation base, defaults to HEAD."
    )

    @model_validator(mode="after")
    def valid_selection(self):
        if (self.action == "list") != (self.name is None):
            raise ValueError("Supply name only for create, switch and delete")
        if self.start_ref and self.action != "create":
            raise ValueError("Only create accepts start_ref")
        return self


class TagRequest(RepositoryRequest):
    action: Literal["list", "create"] = Field("list", description="List or create immutable tags.")
    name: str | None = Field(None, min_length=1, description="New tag name for create.")
    ref: str = Field("HEAD", min_length=1, description="Revision to tag.")
    require_checks: bool = Field(False, description="Require recorded CI checks to pass.")
    required_checks: list[str] | None = Field(None, description="Specific checks required to pass.")
    waiver_reason: str | None = Field(None, description="Audited reason for a gate exception.")
    approved_by: str | None = Field(None, description="Reviewer approving the exception.")
    waiver_expires: str | None = Field(None, description="Exception expiry date in YYYY-MM-DD.")

    @model_validator(mode="after")
    def valid_selection(self):
        if self.action == "list" and self.model_fields_set - {"action", "repo_root"}:
            raise ValueError("List accepts only repo_root and action")
        if self.action == "create" and not self.name:
            raise ValueError("Tag creation requires name")
        if any((self.waiver_reason, self.approved_by, self.waiver_expires)) and not (
            self.waiver_reason
            and self.approved_by
            and (self.require_checks or self.required_checks)
        ):
            raise ValueError("A waiver needs checks, a reason and an approver")
        return self


class CheckoutRequest(RepositoryRequest):
    ref: str = Field(min_length=1, description="Commit ID, tag or branch to extract.")
    output_path: str = Field(
        min_length=1,
        description="New file under the repository, no overwrite.",
        json_schema_extra=path_extra(),
    )


class RevertRequest(McpRequestModel):
    repo_root: str | None = Field(
        None,
        description="Repository root for a local PCB.",
        json_schema_extra=path_extra(),
    )
    board_path: str | None = Field(
        None,
        description="Clean tracked PCB file.",
        json_schema_extra=path_extra(),
    )
    board_ref: str | None = Field(None, description="Board handle from workbench sync.")
    board_token: str | None = Field(None, description="Synchronized workspace token.")
    ref: str = Field(
        min_length=1, description="Restore the PCB and tracked YAML from this revision."
    )
    expected_head: str = Field(min_length=1, description="Exact current HEAD from vcs status.")
    message: str = Field("restore", min_length=1, description="Reason for the reverse commit.")
    author: str = Field("agent", min_length=1, description="Author of the reverse commit.")


class RevisionResponse(McpOutputModel):
    ok: bool = True
    commit_id: str | None = None
    head_commit_id: str | None = None
    transaction_id: str | None = None
