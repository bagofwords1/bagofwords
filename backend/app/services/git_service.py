"""
GitService - Consolidated Git operations for BOW

This service handles all Git-related operations:
- Repository CRUD (create, read, update, delete)
- Connection testing
- Cloning and indexing
- Sync from Git (pull changes from a branch)
- Push to Git (write build contents to a new branch)
- PR creation (GitHub, GitLab, Bitbucket Cloud/Server)
"""

import asyncio
import git
import tempfile
import os
import json
import logging
import shutil
import re
import yaml
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, and_, or_, func, distinct
from urllib.parse import urlparse

from app.models.git_repository import GitRepository
from app.models.data_source import DataSource
from app.models.instruction_build import InstructionBuild
from app.models.organization import Organization
from app.models.user import User
from app.models.metadata_indexing_job import MetadataIndexingJob
from app.models.metadata_resource import MetadataResource
from app.models.instruction import Instruction
from app.errors.redact import redact_error
from app.services.git_hardening import (
    clone_protection_env, is_git_certificate_error, persist_learned_hosts, ssh_command,
    with_https_auth, with_tls_verification,
)
from app.schemas.git_repository_schema import (
    GitRepositoryCreate,
    GitRepositoryUpdate,
    GitRepositorySchema,
)
from app.core.telemetry import telemetry
from app.core.egress import (
    CERTIFICATE_ERROR_HINT, Policy, check_host, env_proxy_for, pinned_async_client, tls_kwargs,
    verify_ssl_flag, _literal_ip,
)
from app.core.url_safety import UnsafeURLError, git_remote_host
from app.utils.env import env_int


logger = logging.getLogger(__name__)



# Upper bound for one network git command (ls-remote, push). A remote that
# accepts the connection and then goes quiet must not hold a request open.
GIT_COMMAND_TIMEOUT = env_int("BOW_GIT_COMMAND_TIMEOUT", 120)
# Transfers slower than this many bytes/second for this many seconds are
# aborted by git itself (http.lowSpeedLimit / http.lowSpeedTime); this is what
# bounds a clone, which has no overall deadline.
GIT_LOW_SPEED_LIMIT = env_int("BOW_GIT_LOW_SPEED_LIMIT", 1000)
GIT_LOW_SPEED_TIME = env_int("BOW_GIT_LOW_SPEED_TIME", 60)


class GitService:
    """Consolidated service for all Git operations."""

    def __init__(self):
        from app.services.metadata_indexing_job_service import MetadataIndexingJobService
        self.metadata_indexing_job_service = MetadataIndexingJobService()

    # ==================== Repository CRUD ====================

    @staticmethod
    def _check_remote(repo_url: str) -> list:
        """Reject remotes git must never be pointed at (local paths, remote
        helpers, cloud metadata; private hosts only with
        ``block_private_outbound``). Returns the validated addresses.
        See app.core.url_safety / app.core.egress."""
        try:
            _, host = git_remote_host(repo_url)
            return check_host(host, Policy.ADMIN, require_resolution=False)
        except UnsafeURLError as e:
            raise HTTPException(status_code=400, detail=redact_error(e))

    @classmethod
    def _git_env(
        cls, repo_url: str, base_env: Optional[Dict[str, str]] = None, *, verify_ssl: bool = True
    ) -> Dict[str, str]:
        """Environment for ONE network git command against ``repo_url``.

        Runs the remote check again right before the command (a host can be
        re-pointed after it was saved) and, for http(s) remotes, pins git's
        libcurl to the address that was just validated
        (``http.curloptResolve`` via ``GIT_CONFIG_*``; git >= 2.37, older
        gits ignore it and keep the check). ssh remotes are checked only.

        ``verify_ssl=False`` (the repository's Verify SSL switch) adds
        ``http.sslVerify=false``; the host check and the pin still apply.
        """
        addrs = cls._check_remote(repo_url)
        env = dict(os.environ if base_env is None else base_env)
        parsed = urlparse(repo_url)
        host = parsed.hostname
        if (
            parsed.scheme in ("http", "https") and addrs and host
            and _literal_ip(host) is None and not env_proxy_for(repo_url)
        ):
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            ip = addrs[0]
            ip_txt = f"[{ip}]" if ip.version == 6 else str(ip)
            try:
                n = int(env.get("GIT_CONFIG_COUNT") or 0)
            except ValueError:
                n = 0
            env[f"GIT_CONFIG_KEY_{n}"] = "http.curloptResolve"
            env[f"GIT_CONFIG_VALUE_{n}"] = f"{host}:{port}:{ip_txt}"
            env["GIT_CONFIG_COUNT"] = str(n + 1)
        env.setdefault("GIT_HTTP_LOW_SPEED_LIMIT", str(GIT_LOW_SPEED_LIMIT))
        env.setdefault("GIT_HTTP_LOW_SPEED_TIME", str(GIT_LOW_SPEED_TIME))
        return with_tls_verification(env, verify_ssl_flag(verify_ssl))

    @staticmethod
    async def _ls_remote(repo_url: str, env: Dict[str, str]) -> str:
        """``git ls-remote`` off the event loop, with a deadline.

        Git is a blocking subprocess: run inline it would stall every other
        request served by this worker for as long as the remote takes."""
        return await asyncio.to_thread(
            git.cmd.Git().ls_remote, repo_url, env=env,
            kill_after_timeout=GIT_COMMAND_TIMEOUT,
        )

    @staticmethod
    def _git_error(e: BaseException) -> str:
        """User-facing text for a failed git operation: an untrusted
        certificate becomes the Verify SSL hint, anything else is redacted."""
        if isinstance(e, HTTPException):  # already user-facing (e.g. from clone_repository)
            return str(e.detail)
        if is_git_certificate_error(str(e)):
            return CERTIFICATE_ERROR_HINT
        return redact_error(e)

    @staticmethod
    def _repo_verify_ssl(repository: Any) -> bool:
        """The repository's Verify SSL switch; anything unset means verify."""
        return verify_ssl_flag(getattr(repository, "verify_ssl", True))

    @staticmethod
    def _clone_env(env: Dict[str, str], repo_url: str) -> Dict[str, str]:
        """Environment for a clone: ``env`` (from ``_git_env`` / ``_pat_env``)
        plus the protections a repository we do not control needs — links
        checked out as plain files, no hooks, no submodules, no remote
        helpers. The server's own git configuration, proxy and CA settings
        keep applying (see git_hardening.CLONE_PROTECTIONS)."""
        return clone_protection_env(env)

    async def _verify_data_source(
        self, db: AsyncSession, data_source_id: str, organization: Organization
    ) -> DataSource:
        """Verify data source exists and belongs to organization."""
        result = await db.execute(
            select(DataSource).where(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        return data_source

    async def _verify_repository(
        self, db: AsyncSession, repository_id: str, organization: Organization, data_source_id: Optional[str] = None
    ) -> GitRepository:
        """Verify repository exists and belongs to organization."""
        if data_source_id:
            # Backwards compatibility: verify with data_source_id
            result = await db.execute(
                select(GitRepository).where(
                    GitRepository.id == repository_id,
                    GitRepository.data_source_id == data_source_id,
                    GitRepository.organization_id == organization.id
                )
            )
        else:
            # Org-level verification
            result = await db.execute(
                select(GitRepository).where(
                    GitRepository.id == repository_id,
                    GitRepository.organization_id == organization.id
                )
            )
        repository = result.scalar_one_or_none()
        if not repository:
            raise HTTPException(status_code=404, detail="Git repository not found")
        return repository
    
    async def list_repositories(
        self, db: AsyncSession, organization: Organization
    ) -> List[GitRepositorySchema]:
        """List all Git repositories for an organization."""
        result = await db.execute(
            select(GitRepository).where(
                GitRepository.organization_id == organization.id
            )
        )
        repositories = result.scalars().all()
        return [GitRepositorySchema.from_orm_with_capabilities(repo) for repo in repositories]

    async def get_repository(
        self, db: AsyncSession, repository_id: str, organization: Organization
    ) -> GitRepositorySchema:
        """Get a specific Git repository by ID."""
        repository = await self._verify_repository(db, repository_id, organization)
        return GitRepositorySchema.from_orm_with_capabilities(repository)

    async def get_repository_by_id(
        self, db: AsyncSession, repository_id: str
    ) -> Optional[GitRepository]:
        """Get a repository by ID without verification."""
        result = await db.execute(
            select(GitRepository).where(GitRepository.id == repository_id)
        )
        return result.scalar_one_or_none()

    async def get_git_repository(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization
    ) -> DataSource:
        """Get git repository for a data source."""
        return await self._verify_data_source(db, data_source_id, organization)

    async def test_connection(
        self,
        db: AsyncSession,
        git_repo: GitRepositoryCreate,
        organization: Organization
    ) -> Dict[str, Any]:
        """Test Git repository connection using provided credentials."""
        self._check_remote(git_repo.repo_url)
        # If data_source_id is provided in the schema, verify it
        if git_repo.data_source_id:
            await self._verify_data_source(db, git_repo.data_source_id, organization)

        try:
            with tempfile.TemporaryDirectory():
                # Use PAT for HTTPS or SSH key for SSH
                if git_repo.access_token:
                    remote_refs = await self._ls_remote_with_pat(
                        git_repo.repo_url,
                        git_repo.access_token,
                        git_repo.access_token_username,
                        verify_ssl=git_repo.verify_ssl,
                    )
                elif git_repo.ssh_key:
                    remote_refs = await self._ls_remote_with_ssh(
                        git_repo.repo_url, git_repo.ssh_key
                    )
                else:
                    # Public repo - no auth
                    remote_refs = await self._ls_remote(
                        git_repo.repo_url,
                        self._git_env(git_repo.repo_url, verify_ssl=git_repo.verify_ssl),
                    )

                # Parse ls-remote output ("<sha>\t<ref>" per line) into exact branch names
                branches = {
                    line.split("\t", 1)[1].removeprefix("refs/heads/")
                    for line in remote_refs.splitlines()
                    if "\trefs/heads/" in line
                }
                branch_name = git_repo.branch or "main"
                if not branches:
                    raise HTTPException(
                        status_code=400,
                        detail="Repository is empty — push an initial commit (e.g. add a README) and try again"
                    )
                if branch_name not in branches:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Git branch '{branch_name}' not found in repository. "
                               f"Available branches: {', '.join(sorted(branches)[:10])}"
                    )

                return {"success": True, "message": "Connection successful"}

        except git.GitCommandError as e:
            raise HTTPException(status_code=400, detail=f"Git error: {self._git_error(e)}")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Connection failed: {self._git_error(e)}")

    async def _ls_remote_with_ssh(self, repo_url: str, ssh_key: str) -> str:
        """List remote refs using SSH key."""
        temp_dir = tempfile.mkdtemp()
        try:
            ssh_key_path = os.path.join(temp_dir, 'id_rsa')
            
            # Write SSH key with proper line endings
            key_lines = ssh_key.strip().split('\n')
            with open(ssh_key_path, 'w') as f:
                for line in key_lines:
                    f.write(line.strip() + '\n')
            
            os.chmod(ssh_key_path, 0o600)
            
            # Validate key format
            import subprocess
            try:
                subprocess.run(
                    ['ssh-keygen', '-y', '-f', ssh_key_path],
                    check=True, capture_output=True, text=True
                )
            except subprocess.CalledProcessError as e:
                raise HTTPException(status_code=400, detail=f"Invalid SSH key format: {e.stderr}")
            
            git_env = self._git_env(repo_url)
            git_env["GIT_SSH_COMMAND"] = ssh_command(ssh_key_path)

            return await self._ls_remote(repo_url, git_env)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
            persist_learned_hosts()

    async def _ls_remote_with_pat(
        self, repo_url: str, access_token: str, username: Optional[str] = None,
        *, verify_ssl: bool = True,
    ) -> str:
        """List remote refs using Personal Access Token (HTTPS)."""
        # Convert SSH URL to HTTPS if needed
        https_url = self._https_url(repo_url)
        return await self._ls_remote(
            https_url, self._pat_env(https_url, access_token, username, verify_ssl=verify_ssl)
        )

    @staticmethod
    def _https_url(repo_url: str) -> str:
        """The repo's HTTPS URL, WITHOUT credentials (git@host:path → https)."""
        if repo_url.startswith('https://'):
            parsed = urlparse(repo_url)
            # Drop any userinfo someone pasted into the saved URL.
            return f"https://{parsed.hostname}{':' + str(parsed.port) if parsed.port else ''}{parsed.path}"
        ssh_match = re.match(r'git@([^:]+):(.+)', repo_url)
        if ssh_match:
            return f"https://{ssh_match.group(1)}/{ssh_match.group(2)}"
        raise ValueError(f"Unsupported URL format: {repo_url}")

    def _pat_env(
        self, https_url: str, access_token: str, username: Optional[str] = None,
        *, verify_ssl: bool = True,
    ) -> Dict[str, str]:
        """Env for one git command authenticating with a PAT over HTTPS.

        The token goes in a per-command Authorization header (``GIT_CONFIG_*``)
        rather than the remote URL, so it is never written into the clone's
        ``.git/config``. When no username is supplied, `x-access-token` keeps
        git from reading the bare token as a username (GitHub's convention;
        GitLab ignores the username for a token).
        """
        return with_https_auth(
            self._git_env(https_url, verify_ssl=verify_ssl), username or 'x-access-token', access_token
        )

    async def create_git_repository(
        self,
        db: AsyncSession,
        git_repo: GitRepositoryCreate,
        current_user: User,
        organization: Organization
    ) -> GitRepositorySchema:
        """Create a new Git repository integration."""
        # If data_source_id is provided, verify it exists
        data_source_id = git_repo.data_source_id
        if data_source_id:
            await self._verify_data_source(db, data_source_id, organization)

        # Test connection before creating
        connection_test = await self.test_connection(db, git_repo, organization)
        if not connection_test["success"]:
            raise HTTPException(
                status_code=400,
                detail=f"Git repository connection test failed: {connection_test['message']}"
            )
        
        git_repository = GitRepository(
            provider=git_repo.provider,
            repo_url=git_repo.repo_url,
            branch=git_repo.branch,
            user_id=current_user.id,
            organization_id=organization.id,
            data_source_id=data_source_id,
            status="pending",
            auto_publish=git_repo.auto_publish,
            default_load_mode=git_repo.default_load_mode,
            custom_host=git_repo.custom_host,
            write_enabled=git_repo.write_enabled,
            verify_ssl=git_repo.verify_ssl,
            access_token_username=git_repo.access_token_username,
        )

        if git_repo.ssh_key:
            git_repository.encrypt_ssh_key(git_repo.ssh_key)

        if git_repo.access_token:
            git_repository.encrypt_access_token(git_repo.access_token)

        db.add(git_repository)
        await db.commit()
        await db.refresh(git_repository)

        # Telemetry
        try:
            host = urlparse(git_repo.repo_url).hostname
        except Exception:
            host = None
        
        try:
            await telemetry.capture(
                "git_repository_created",
                {
                    "repository_id": str(git_repository.id),
                    "provider": git_repository.provider,
                    "branch": git_repository.branch,
                    "data_source_id": data_source_id,
                    "repo_host": host,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        await self.index_git_repository(db, git_repository.id, organization)

        return GitRepositorySchema.from_orm_with_capabilities(git_repository)

    async def update_git_repository(
        self,
        db: AsyncSession,
        repository_id: str,
        git_repo: GitRepositoryUpdate,
        organization: Organization
    ) -> GitRepositorySchema:
        """Update an existing Git repository integration."""
        repository = await self._verify_repository(db, repository_id, organization)

        update_data = git_repo.dict(exclude_unset=True)
        if "verify_ssl" in update_data and update_data["verify_ssl"] is None:
            update_data.pop("verify_ssl")  # NOT NULL column: null means "leave as is"
        if update_data.get("verify_ssl") is False:
            logger.warning("git repository %s: TLS certificate verification turned off", repository_id)
        if update_data.get("repo_url"):
            self._check_remote(update_data["repo_url"])

        # Handle encrypted fields separately
        if git_repo.ssh_key:
            repository.encrypt_ssh_key(git_repo.ssh_key)
            update_data.pop('ssh_key', None)

        if git_repo.access_token:
            repository.encrypt_access_token(git_repo.access_token)
            update_data.pop('access_token', None)

        if update_data:
            await db.execute(
                update(GitRepository)
                .where(GitRepository.id == repository_id)
                .values(**update_data)
            )
            await db.commit()
            await db.refresh(repository)

        return GitRepositorySchema.from_orm_with_capabilities(repository)

    async def get_linked_instructions_count(
        self,
        db: AsyncSession,
        repository_id: str,
        organization: Organization
    ) -> Dict[str, int]:
        """Get the count of instructions linked to a git repository.

        Supports both:
        - New flow: instructions matched by source_file_path prefix (repo_name/)
        - Legacy flow: instructions linked via source_metadata_resource_id

        Returns the count of distinct instructions matching either criteria.
        """
        from app.core.git_file_walker import extract_repo_name

        repository = await self._verify_repository(db, repository_id, organization)
        repo_name = extract_repo_name(repository.repo_url)

        # Build the path-based predicate (new flow)
        path_predicate = and_(
            Instruction.source_file_path.like(f'{repo_name}/%'),
            Instruction.source_sync_enabled == True,
            Instruction.organization_id == organization.id,
            Instruction.deleted_at == None,
        )

        # Build the resource-based predicate (legacy flow)
        resource_predicate = None
        data_source_id = repository.data_source_id
        if data_source_id:
            indexing_jobs_result = await self.metadata_indexing_job_service.get_indexing_jobs(
                db, data_source_id, organization
            )
        else:
            jobs_result = await db.execute(
                select(MetadataIndexingJob).where(
                    MetadataIndexingJob.git_repository_id == repository_id
                )
            )
            indexing_jobs_result = {"items": jobs_result.scalars().all()}
        metadata_indexing_jobs = indexing_jobs_result.get("items", []) if isinstance(indexing_jobs_result, dict) else []
        job_ids = [job.id for job in metadata_indexing_jobs]

        if job_ids or data_source_id:
            if data_source_id and job_ids:
                resources_stmt = select(MetadataResource.id).where(
                    (MetadataResource.metadata_indexing_job_id.in_(job_ids)) |
                    (MetadataResource.data_source_id == data_source_id)
                )
            elif job_ids:
                resources_stmt = select(MetadataResource.id).where(
                    MetadataResource.metadata_indexing_job_id.in_(job_ids)
                )
            else:
                resources_stmt = select(MetadataResource.id).where(
                    MetadataResource.data_source_id == data_source_id
                )

            resources_result = await db.execute(resources_stmt)
            resource_ids = [row[0] for row in resources_result.all()]

            if resource_ids:
                resource_predicate = and_(
                    Instruction.source_metadata_resource_id.in_(resource_ids),
                    Instruction.source_sync_enabled == True,
                    Instruction.deleted_at == None,
                )

        # Count distinct instruction IDs matching either predicate
        if resource_predicate is not None:
            combined_stmt = select(func.count(distinct(Instruction.id))).where(
                or_(path_predicate, resource_predicate)
            )
        else:
            # If no legacy resources, just use path predicate
            combined_stmt = select(func.count(distinct(Instruction.id))).where(
                path_predicate
            )

        result = await db.execute(combined_stmt)
        count = result.scalar() or 0

        return {"instruction_count": count}

    async def delete_git_repository(
        self,
        db: AsyncSession,
        repository_id: str,
        organization: Organization,
        user_id: Optional[str] = None
    ) -> Dict[str, str]:
        """Delete a Git repository and associated indexing jobs and resources."""
        from app.core.git_file_walker import extract_repo_name

        repository = await self._verify_repository(db, repository_id, organization)
        data_source_id = repository.data_source_id
        repo_name = extract_repo_name(repository.repo_url)

        # Find related indexing jobs
        if data_source_id:
            indexing_jobs_result = await self.metadata_indexing_job_service.get_indexing_jobs(
                db, data_source_id, organization
            )
            metadata_indexing_jobs = indexing_jobs_result.get("items", []) if isinstance(indexing_jobs_result, dict) else []
        else:
            jobs_result = await db.execute(
                select(MetadataIndexingJob).where(
                    MetadataIndexingJob.git_repository_id == repository_id
                )
            )
            metadata_indexing_jobs = jobs_result.scalars().all()

        job_ids = [job.id for job in metadata_indexing_jobs]

        # Find resources (legacy flow)
        if data_source_id and job_ids:
            resources_to_delete_stmt = select(MetadataResource).where(
                (MetadataResource.metadata_indexing_job_id.in_(job_ids)) |
                (MetadataResource.data_source_id == data_source_id)
            )
        elif job_ids:
            resources_to_delete_stmt = select(MetadataResource).where(
                MetadataResource.metadata_indexing_job_id.in_(job_ids)
            )
        elif data_source_id:
            resources_to_delete_stmt = select(MetadataResource).where(
                MetadataResource.data_source_id == data_source_id
            )
        else:
            resources_to_delete_stmt = None

        resources_to_delete = []
        if resources_to_delete_stmt is not None:
            resources_result = await db.execute(resources_to_delete_stmt)
            resources_to_delete = resources_result.scalars().all()

        resource_ids = [r.id for r in resources_to_delete]
        job_ids_to_delete = [job.id for job in metadata_indexing_jobs]

        # Collect ALL instructions to delete (both legacy + new flow)
        instructions_to_delete = []

        # Legacy flow: instructions linked via MetadataResource
        if resource_ids:
            legacy_stmt = select(Instruction).where(
                and_(
                    Instruction.source_metadata_resource_id.in_(resource_ids),
                    Instruction.source_sync_enabled == True,
                    Instruction.deleted_at == None,
                )
            )
            legacy_result = await db.execute(legacy_stmt)
            instructions_to_delete.extend(legacy_result.scalars().all())

        # New flow: instructions matched by source_file_path prefix
        path_stmt = select(Instruction).where(
            and_(
                Instruction.source_file_path.like(f'{repo_name}/%'),
                Instruction.source_sync_enabled == True,
                Instruction.organization_id == organization.id,
                Instruction.deleted_at == None,
            )
        )
        path_result = await db.execute(path_stmt)
        path_instructions = path_result.scalars().all()

        # Deduplicate by id
        seen_ids = {inst.id for inst in instructions_to_delete}
        for inst in path_instructions:
            if inst.id not in seen_ids:
                instructions_to_delete.append(inst)
                seen_ids.add(inst.id)

        instruction_ids_to_delete = [inst.id for inst in instructions_to_delete]

        # Create deletion build
        if instruction_ids_to_delete:
            try:
                from app.services.build_service import BuildService
                build_service = BuildService()

                org_id = repository.organization_id

                deletion_build = await build_service.get_or_create_draft_build(
                    db, org_id, source='git', user_id=user_id
                )
                for instruction_id in instruction_ids_to_delete:
                    await build_service.remove_from_build(db, deletion_build.id, instruction_id)

                deletion_build.title = "Removed git integration"
                await db.commit()
                await db.refresh(deletion_build)

                await build_service.submit_build(db, deletion_build.id)
                await build_service.approve_build(db, deletion_build.id, approved_by_user_id=user_id)
                await build_service.promote_build(db, deletion_build.id)
                logger.info(f"Created deletion build {deletion_build.id}")
            except Exception as build_error:
                logger.warning(f"Failed to create deletion build: {build_error}")

        # Soft-delete instructions
        for instruction in instructions_to_delete:
            instruction.deleted_at = datetime.utcnow()
            instruction.source_metadata_resource_id = None
            logger.debug(f"Soft-deleted instruction {instruction.id}")

        if instructions_to_delete:
            logger.info(f"Soft-deleted {len(instructions_to_delete)} instructions")
            await db.commit()

        # Delete resources (legacy)
        if resource_ids:
            resources_stmt = select(MetadataResource).where(MetadataResource.id.in_(resource_ids))
            resources_result = await db.execute(resources_stmt)
            resources = resources_result.scalars().all()
            for resource in resources:
                await db.delete(resource)
            await db.commit()

        # Delete indexing jobs
        if job_ids_to_delete:
            jobs_stmt = select(MetadataIndexingJob).where(MetadataIndexingJob.id.in_(job_ids_to_delete))
            jobs_result = await db.execute(jobs_stmt)
            jobs = jobs_result.scalars().all()
            for job in jobs:
                await db.delete(job)
            await db.commit()

        # Delete repository
        repo_stmt = select(GitRepository).where(GitRepository.id == repository_id)
        repo_result = await db.execute(repo_stmt)
        repository = repo_result.scalar_one_or_none()
        if repository:
            await db.delete(repository)
            await db.commit()

        logger.info(f"Deleted GitRepository {repository_id}")
        return {"message": "Repository and associated data deleted successfully"}

    # ==================== Cloning and Indexing ====================

    def _detect_project_types(self, repo_path: str) -> List[str]:
        """Detect known project types within the cloned repository path."""
        detected_types = []
        repo_root = Path(repo_path)

        if (repo_root / 'dbt_project.yml').is_file():
            detected_types.append('dbt')

        if list(repo_root.glob('**/*.model.lkml')) or list(repo_root.glob('**/*.lkml')):
            detected_types.append('lookml')

        if list(repo_root.glob('**/*.md')):
            detected_types.append('markdown')

        if list(repo_root.glob('**/*.tds')) or list(repo_root.glob('**/*.tdsx')):
            detected_types.append('tableau')

        if (repo_root / 'dataform.json').is_file() or list(repo_root.glob('**/*.sqlx')):
            detected_types.append('dataform')

        if not detected_types:
            logger.warning(f"No known project type detected in {repo_path}")

        return detected_types

    async def index_git_repository(
        self,
        db: AsyncSession,
        repository_id: str,
        organization: Organization
    ) -> Dict[str, str]:
        """Index/sync a Git repository using the file-based flow."""
        from app.core.git_file_walker import extract_repo_name

        repository = await self._verify_repository(db, repository_id, organization)
        data_source_id = repository.data_source_id  # May be None for org-level repos
        repo_name = extract_repo_name(repository.repo_url)

        try:
            temp_dir = tempfile.mkdtemp()
            await self.clone_repository(repository, temp_dir)

            await self.metadata_indexing_job_service.start_indexing_background(
                db=db,
                repository_id=repository.id,
                repo_path=temp_dir,
                data_source_id=data_source_id,
                organization=organization,
                repo_name=repo_name,
            )

            repository.status = "indexing"
            await db.commit()
            await db.refresh(repository)

            return {"status": "success", "message": "Repository indexing started in background"}

        except Exception as e:
            repository.status = "failed"
            await db.commit()
            raise HTTPException(status_code=500, detail=f"Failed to index repository: {self._git_error(e)}")

    async def clone_repository(
        self,
        repository: GitRepository,
        clone_dir: str,
        branch: Optional[str] = None
    ) -> git.Repo:
        """
        Clone a git repository to a directory.
        
        Args:
            repository: GitRepository model with credentials
            clone_dir: Directory to clone into
            branch: Optional branch to clone (defaults to repository.branch)
        """
        target_branch = branch or repository.branch
        self._check_remote(repository.repo_url)

        try:
            if repository.has_access_token:
                # Clone via HTTPS with PAT
                pat = repository.decrypt_access_token()
                https_url = self._https_url(repository.repo_url)
                repo = await asyncio.to_thread(
                    git.Repo.clone_from,
                    https_url,
                    clone_dir,
                    branch=target_branch,
                    depth=1,
                    env=self._clone_env(
                        self._pat_env(
                            https_url, pat, repository.access_token_username,
                            verify_ssl=self._repo_verify_ssl(repository),
                        ), https_url
                    ),
                    multi_options=["--single-branch", "--no-tags"]
                )
            elif repository.has_ssh_key:
                # Clone via SSH
                ssh_dir = tempfile.mkdtemp()
                try:
                    ssh_key_path = os.path.join(ssh_dir, 'id_rsa')
                    ssh_key_data = repository.decrypt_ssh_key()

                    key_lines = ssh_key_data.strip().split('\n')
                    with open(ssh_key_path, 'w') as f:
                        for line in key_lines:
                            f.write(line.strip() + '\n')

                    os.chmod(ssh_key_path, 0o600)

                    git_env = self._clone_env(self._git_env(repository.repo_url, verify_ssl=self._repo_verify_ssl(repository)), repository.repo_url)
                    git_env["GIT_SSH_COMMAND"] = ssh_command(ssh_key_path)

                    repo = await asyncio.to_thread(
                    git.Repo.clone_from,
                        repository.repo_url,
                        clone_dir,
                        branch=target_branch,
                        depth=1,
                        env=git_env,
                        multi_options=["--single-branch", "--no-tags"]
                    )
                finally:
                    shutil.rmtree(ssh_dir, ignore_errors=True)
                    persist_learned_hosts()
            else:
                # Public repo - no auth
                repo = await asyncio.to_thread(
                    git.Repo.clone_from,
                    repository.repo_url,
                    clone_dir,
                    branch=target_branch,
                    depth=1,
                    env=self._clone_env(self._git_env(repository.repo_url, verify_ssl=self._repo_verify_ssl(repository)), repository.repo_url),
                    multi_options=["--single-branch", "--no-tags"]
                )

            return repo
        except git.GitCommandError as e:
            raise HTTPException(status_code=500, detail=f"Failed to clone repository: {self._git_error(e)}")

    async def get_indexing_job_status(
        self,
        db: AsyncSession,
        repository_id: str,
        organization: Organization
    ) -> Dict[str, Any]:
        """Get current indexing job status with progress percentage."""
        await self._verify_repository(db, repository_id, organization)

        result = await db.execute(
            select(MetadataIndexingJob)
            .where(MetadataIndexingJob.git_repository_id == repository_id)
            .order_by(MetadataIndexingJob.created_at.desc())
            .limit(1)
        )
        job = result.scalar_one_or_none()

        if not job:
            return {"status": "none", "progress": 0}

        progress = 0
        if job.total_files and job.total_files > 0:
            progress = int((job.processed_files or 0) / job.total_files * 100)

        return {
            "status": job.status,
            "phase": job.current_phase,
            "progress": progress,
            "processed_files": job.processed_files or 0,
            "total_files": job.total_files or 0,
            "error_message": job.error_message,
        }

    # ==================== Sync Branch (Git -> BOW) ====================

    async def sync_branch(
        self,
        db: AsyncSession,
        repository_id: str,
        branch: str,
        organization: Organization,
        user_id: Optional[str] = None
    ) -> InstructionBuild:
        """
        Sync a specific branch from Git to BOW.
        Creates a DRAFT build with the contents of that branch.
        
        Use case: User creates a feature branch in Git, creates a PR,
        then triggers this to create a BOW build for testing.
        
        Args:
            repository_id: The git repository ID
            branch: The branch name to sync (e.g., "feature/new-metric")
            organization: The organization
            user_id: Optional user triggering the sync
            
        Returns:
            The created draft InstructionBuild
        """
        # Get repository
        result = await db.execute(
            select(GitRepository).where(
                GitRepository.id == repository_id,
                GitRepository.organization_id == organization.id
            )
        )
        repository = result.scalar_one_or_none()
        if not repository:
            raise HTTPException(status_code=404, detail="Git repository not found")

        try:
            from app.core.git_file_walker import extract_repo_name

            # Clone the specific branch
            temp_dir = tempfile.mkdtemp()
            logger.info(f"Syncing branch '{branch}' from repository {repository_id}")

            repo = await self.clone_repository(repository, temp_dir, branch=branch)
            commit_sha = repo.head.commit.hexsha
            repo_name = extract_repo_name(repository.repo_url)

            # Create a draft build for this branch sync
            from app.services.build_service import BuildService
            build_service = BuildService()

            build = await build_service.create_build(
                db=db,
                org_id=organization.id,
                source='git',
                user_id=user_id,
                commit_sha=commit_sha,
                branch=branch,
                copy_from_main=False,  # Start fresh from the branch
            )

            logger.info(f"Created draft build {build.id} for branch '{branch}'")

            # Start file-based indexing in background with this build
            await self.metadata_indexing_job_service.start_indexing_background(
                db=db,
                repository_id=repository.id,
                repo_path=temp_dir,
                data_source_id=repository.data_source_id,
                organization=organization,
                repo_name=repo_name,
                build_id=build.id,
            )

            return build

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to sync branch '{branch}': {e}")
            raise HTTPException(status_code=500, detail=f"Failed to sync branch: {self._git_error(e)}")

    # ==================== Push Build (BOW -> Git) ====================

    async def push_build(
        self,
        db: AsyncSession,
        build_id: str,
        repository_id: str,
        organization: Organization,
        user_id: Optional[str] = None,
        create_pr: bool = False,
    ) -> Dict[str, Any]:
        """
        Push a BOW build to a new Git branch.
        Optionally creates a PR.
        
        Args:
            build_id: The build to push
            repository_id: The git repository to push to
            organization: The organization
            user_id: Optional user triggering the push
            create_pr: If True, also create a PR (requires PAT)
            
        Returns:
            Dict with branch_name, pushed (bool), pr_url (if created)
        """
        # Get repository
        result = await db.execute(
            select(GitRepository).where(
                GitRepository.id == repository_id,
                GitRepository.organization_id == organization.id
            )
        )
        repository = result.scalar_one_or_none()
        if not repository:
            raise HTTPException(status_code=404, detail="Git repository not found")

        if not repository.can_push:
            raise HTTPException(
                status_code=400,
                detail="Repository is not configured for write operations. Add SSH key or PAT."
            )

        # Get build
        from app.services.build_service import BuildService
        build_service = BuildService()
        build = await build_service.get_build(db, build_id)
        
        if not build:
            raise HTTPException(status_code=404, detail="Build not found")
        
        if build.organization_id != organization.id:
            raise HTTPException(status_code=403, detail="Build does not belong to this organization")

        # Generate branch name: BOW-<build_number>
        branch_name = f"BOW-{build.build_number}"
        
        try:
            temp_dir = tempfile.mkdtemp()
            logger.info(f"Pushing build {build_id} to branch '{branch_name}'")

            # Clone the default branch (full clone for pushing)
            repo = await self._clone_for_push(repository, temp_dir)

            # Create new branch
            repo.git.checkout('-b', branch_name)

            # Write build contents to files
            skipped_no_target = await self._write_build_to_repo(db, build, temp_dir, user_id=user_id)

            # Commit changes
            repo.git.add('-A')
            
            # Check if there are changes to commit
            if repo.is_dirty() or repo.untracked_files:
                commit_message = f"BOW #{build.build_number}"
                if build.title:
                    commit_message += f": {build.title}"
                repo.index.commit(commit_message)
                
                # Push the branch
                await self._push_branch(repository, repo, branch_name)
                
                # Update build with git info
                build.git_branch_name = branch_name
                build.git_pushed_at = datetime.utcnow()
                
                pr_url = None
                if create_pr and repository.can_create_pr:
                    # Include build title in PR if available
                    pr_title = f"BOW #{build.build_number}"
                    if build.title:
                        pr_title += f": {build.title}"
                    
                    pr_url = await self.create_pr(
                        repository=repository,
                        source_branch=branch_name,
                        target_branch=repository.branch or "main",
                        title=pr_title,
                        description=f"Automated PR from BOW build #{build.build_number}",
                    )
                    build.git_pr_url = pr_url
                
                await db.commit()
                await db.refresh(build)
                
                logger.info(f"Pushed build {build_id} to branch '{branch_name}', PR: {pr_url}")
                
                return {
                    "branch_name": branch_name,
                    "pushed": True,
                    "pr_url": pr_url,
                    "build_id": build_id,
                    "skipped_instructions": skipped_no_target,
                }
            else:
                return {
                    "branch_name": branch_name,
                    "pushed": False,
                    "message": "No changes to push",
                    "build_id": build_id,
                    "skipped_instructions": skipped_no_target,
                }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to push build {build_id}: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to push build: {self._git_error(e)}")
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _clone_for_push(self, repository: GitRepository, clone_dir: str) -> git.Repo:
        """Clone repository for push operations (full clone, not shallow)."""
        self._check_remote(repository.repo_url)
        target_branch = repository.branch or "main"
        
        if repository.has_access_token:
            pat = repository.decrypt_access_token()
            https_url = self._https_url(repository.repo_url)
            return await asyncio.to_thread(
                    git.Repo.clone_from,
                https_url, clone_dir, branch=target_branch,
                env=self._clone_env(
                    self._pat_env(
                        https_url, pat, repository.access_token_username,
                        verify_ssl=self._repo_verify_ssl(repository),
                    ), https_url
                ),
            )
        elif repository.has_ssh_key:
            ssh_dir = tempfile.mkdtemp()
            try:
                ssh_key_path = os.path.join(ssh_dir, 'id_rsa')
                ssh_key_data = repository.decrypt_ssh_key()

                key_lines = ssh_key_data.strip().split('\n')
                with open(ssh_key_path, 'w') as f:
                    for line in key_lines:
                        f.write(line.strip() + '\n')

                os.chmod(ssh_key_path, 0o600)

                git_env = self._clone_env(self._git_env(repository.repo_url, verify_ssl=self._repo_verify_ssl(repository)), repository.repo_url)
                git_env["GIT_SSH_COMMAND"] = ssh_command(ssh_key_path)

                return await asyncio.to_thread(
                    git.Repo.clone_from,
                    repository.repo_url, clone_dir, branch=target_branch, env=git_env
                )
            finally:
                shutil.rmtree(ssh_dir, ignore_errors=True)
                persist_learned_hosts()
        else:
            raise HTTPException(status_code=400, detail="No credentials configured for push")

    async def _push_branch(self, repository: GitRepository, repo: git.Repo, branch_name: str):
        """Push a branch to the remote.
        
        Uses --force to allow updating existing branches. This is safe because:
        - Branch names are unique per build (BOW-{build_number})
        - Re-pushing a build should update the branch with latest changes
        - These are feature branches, not protected branches
        """
        if repository.has_access_token:
            # The clone's remote URL carries no credentials; the PAT rides in a
            # per-command header. The host is re-checked (and re-pinned) here.
            push_url = next(repo.remote('origin').urls)
            env = self._pat_env(
                push_url, repository.decrypt_access_token(), repository.access_token_username,
                verify_ssl=self._repo_verify_ssl(repository),
            )
            await asyncio.to_thread(
                repo.git.push, 'origin', branch_name, '--set-upstream', '--force',
                env=env, kill_after_timeout=GIT_COMMAND_TIMEOUT,
            )
        elif repository.has_ssh_key:
            ssh_dir = tempfile.mkdtemp()
            try:
                ssh_key_path = os.path.join(ssh_dir, 'id_rsa')
                ssh_key_data = repository.decrypt_ssh_key()

                key_lines = ssh_key_data.strip().split('\n')
                with open(ssh_key_path, 'w') as f:
                    for line in key_lines:
                        f.write(line.strip() + '\n')

                os.chmod(ssh_key_path, 0o600)

                git_env = self._git_env(repository.repo_url, verify_ssl=self._repo_verify_ssl(repository))
                git_env["GIT_SSH_COMMAND"] = ssh_command(ssh_key_path)

                await asyncio.to_thread(
                    repo.git.push, 'origin', branch_name, '--set-upstream', '--force',
                    env=git_env, kill_after_timeout=GIT_COMMAND_TIMEOUT,
                )
            finally:
                shutil.rmtree(ssh_dir, ignore_errors=True)
                persist_learned_hosts()

    async def _resolve_reference_names(
        self, db: AsyncSession, references_json: list
    ) -> list[str]:
        """
        Resolve references to simple table names (e.g., "public.payment").
        Preserves original order from references_json.
        """
        from app.models.datasource_table import DataSourceTable
        
        # Collect IDs that need lookup
        table_ids_to_lookup = []
        for ref in references_json:
            if isinstance(ref, dict):
                if not ref.get('display_text') and ref.get('object_type') == 'datasource_table' and ref.get('object_id'):
                    table_ids_to_lookup.append(ref['object_id'])
        
        # Batch lookup and build id->name map
        table_id_to_name = {}
        if table_ids_to_lookup:
            stmt = select(DataSourceTable.id, DataSourceTable.name).where(
                DataSourceTable.id.in_(table_ids_to_lookup)
            )
            result = await db.execute(stmt)
            table_id_to_name = {row.id: row.name for row in result}
        
        # Build output in original order
        simple_refs = []
        for ref in references_json:
            if isinstance(ref, dict):
                display = ref.get('display_text')
                if display:
                    simple_refs.append(display)
                elif ref.get('object_type') == 'datasource_table' and ref.get('object_id'):
                    name = table_id_to_name.get(ref['object_id'])
                    if name:
                        simple_refs.append(name)
            elif isinstance(ref, str):
                simple_refs.append(ref)
        
        return simple_refs

    # Folders written by the OLD by-category layout. Swept once (on migration,
    # when no manifest exists yet) and reserved so an agent named e.g. "General"
    # can never own one and have the sweep delete notes left in it.
    _LEGACY_DIRS = ("general", "code", "data-modeling", "visualizations", "dashboard", "system")

    @staticmethod
    def _slugify(value: str) -> str:
        """Filesystem-safe slug: keep word chars (Unicode-aware), spaces -> '-', lower."""
        from app.services.git_folder_layout import slug
        return slug(value)

    @staticmethod
    def _is_within(path: Path, root: Path) -> bool:
        """True iff `path` resolves to a location inside `root` - no escape via an
        absolute entry, '..', or a symlink. Guards the prune so a crafted manifest
        can never make the server delete a file outside bow/."""
        try:
            return path.resolve().is_relative_to(root.resolve())
        except (OSError, ValueError):
            return False

    async def _write_build_to_repo(
        self, db: AsyncSession, build: InstructionBuild, repo_path: str, user_id: str | None = None
    ) -> List[str]:
        """
        Write build contents to the repository directory as markdown files.
        
        Linked files stay in Git. Unlinked files retain their source path.
        A single folder target uses bow/folders/<hierarchy>/; an agent there
        uses its agents/<name>/ subdirectory. Multi-target rules have one file
        under bow/shared and carry precise targets in YAML frontmatter.

        Returns the titles of targeted instructions left out because they no
        longer target any live agent or folder (agent deleted, or detached
        from their last folder).
        """
        from app.services.build_service import BuildService

        build_service = BuildService()
        contents = await build_service.get_build_contents(db, build.id)
        # Deterministic order (get_build_contents has no ORDER BY) so which of two
        # same-title instructions gets the id suffix is stable across pushes.
        contents = sorted(contents, key=lambda c: (c.instruction.id if c.instruction else ""))

        # Organize user-created instructions by agent (data source). Pin the
        # placement to each version's snapshot (data_source_ids), not the live
        # associations, so old / rollback builds keep the scope they were cut
        # with. Resolve agent names + stable folder names once up front.
        from app.services.git_folder_layout import GitFolderLayout
        layout = await GitFolderLayout.load(db, build.organization_id)

        from app.core.permission_resolver import resolve_permissions
        rights = await resolve_permissions(db, user_id, build.organization_id) if user_id else None
        bow_root = Path(repo_path) / "bow"
        # Paths this push writes under bow/ (repo-relative, posix) - used both as
        # the next manifest and to decide what the prune may remove.
        written_rel: set = set()
        # Linked-git files to protect from the prune even if not (re)written.
        keep_paths: set = set()
        # Filenames already used per folder, to avoid same-title overwrites.
        used_filenames: Dict[str, set] = {}

        written_count = 0
        skipped_linked = 0
        skipped_no_version = 0
        # Targeted rules left with no live agent/folder (their agent was deleted,
        # or they were detached from their last folder) apply to nobody: leave
        # them out (one such rule must not fail the whole push) and report them.
        skipped_no_target: List[str] = []

        for content in contents:
            version = content.instruction_version
            instruction = content.instruction
            
            if not version:
                skipped_no_version += 1
                continue

            # RULE 1: Skip linked git instructions - they're already in Git.
            # Preserve their file so the cleanup below never prunes it.
            if instruction.source_type == 'git' and instruction.source_sync_enabled:
                logger.debug(f"Skipping linked git instruction: {instruction.source_file_path}")
                if instruction.source_file_path:
                    keep_paths.add((Path(repo_path) / instruction.source_file_path).resolve())
                skipped_linked += 1
                continue
            
            # agents are written to frontmatter only for instructions shared
            # across multiple agents (a single agent is implied by its folder).
            ds_ids = [d for d in version.data_source_ids or [] if d in layout.agents]
            # A deleted folder is gone from the layout just like a deleted agent:
            # drop it from the targets (the no-target rule below reports the rule
            # if nothing is left) instead of failing the whole push.
            folder_ids = [fid for fid in version.folder_ids or [] if fid in layout.folders]
            if rights and any(not rights.has_resource_permission("folder", fid, "view") for fid in folder_ids):
                raise ValueError("Cannot export an unavailable folder")
            if rights:
                # A directory path discloses every ancestor, including for agent-only rules.
                paths = [layout.folders[fid] for fid in folder_ids] + [layout.agents[aid] for aid in ds_ids]
                for fid, parent_path in layout.folders.items():
                    if any(path == parent_path or path.startswith(parent_path + '/') for path in paths):
                        if not rights.has_resource_permission("folder", fid, "view"):
                            raise ValueError("Cannot export an unavailable folder path")
            targets = sorted([layout.folders[f] for f in folder_ids] + [layout.agents[d] for d in ds_ids])
            if not targets and version.scope_mode == "targeted":
                # Never fall back to global/: on sync-back that would widen the
                # rule to every agent.
                skipped_no_target.append(version.title or instruction.title or str(instruction.id))
                continue
            agent_names = sorted(layout.names[d] for d in ds_ids) if len(targets) > 1 else []

            # RULE 2: Unlinked git instruction - write to original path (preserve extension)
            if instruction.source_file_path:
                filepath = Path(repo_path) / instruction.source_file_path
                if not self._is_within(filepath, Path(repo_path)):
                    raise ValueError('Invalid Git export path')
                filepath.parent.mkdir(parents=True, exist_ok=True)
            else:
                # RULE 3: User-created instruction - organize by agent (data source).
                # Keep only agents that still resolve (drops soft-deleted / unknown).
                # One agent -> that agent's folder; none (applies to all, or a
                # legacy untargeted rule whose agents were all deleted) -> "global"; several -> "shared", with
                # the agent names recorded in the frontmatter.
                folder = targets[0] if len(targets) == 1 else ('shared' if targets else 'global')

                bow_dir = bow_root / folder
                if not self._is_within(bow_dir, Path(repo_path)):
                    raise ValueError("Invalid Git export directory")
                bow_dir.mkdir(parents=True, exist_ok=True)

                safe_title = self._slugify(version.title or instruction.title or '') or str(instruction.id)
                # Disambiguate same-title instructions in one folder so the later
                # one does not silently overwrite the earlier one.
                folder_used = used_filenames.setdefault(folder, set())
                filename = f"{safe_title}.md"
                if filename in folder_used:
                    filename = f"{safe_title}-{instruction.id[:8]}.md"
                folder_used.add(filename)
                filepath = bow_dir / filename

            # Frontmatter carries the agents (for shared instructions) and the
            # table references. status, load_mode, category stay BOW-only
            # metadata - not written to git - to avoid noisy diffs and let git
            # be the source of truth for content.
            simple_refs = []
            if version.references_json and isinstance(version.references_json, list):
                simple_refs = await self._resolve_reference_names(db, version.references_json)

            # Emit frontmatter via yaml.safe_dump so names/refs with YAML-special
            # characters (":", leading "-"/"#", "777", "yes", ...) stay valid and
            # re-parse cleanly on sync-back.
            frontmatter: Dict[str, Any] = {"bow_instruction_id": str(instruction.id)}
            if targets:
                frontmatter['bow_targets'] = targets
            if agent_names:
                frontmatter['agents'] = agent_names
            if simple_refs:
                frontmatter['references'] = simple_refs

            if not self._is_within(filepath, Path(repo_path)):
                raise ValueError("Invalid Git export path")
            with open(filepath, 'w') as f:
                if frontmatter:
                    f.write("---\n")
                    f.write(yaml.safe_dump(
                        frontmatter,
                        default_flow_style=False,
                        allow_unicode=True,
                        sort_keys=False,
                    ))
                    f.write("---\n\n")
                if version.title:
                    f.write(f"# {version.title}\n\n")
                f.write(version.text or "")

            if bow_root in filepath.parents:
                written_rel.add(filepath.relative_to(repo_path).as_posix())
            written_count += 1
            logger.debug(f"Wrote instruction to {filepath}")

        # Prune only files BOW itself wrote, so hand-authored notes/READMEs and
        # Git-owned files under bow/ are never deleted. Candidates come from the
        # previous push's manifest; the legacy by-category folders are swept only
        # once, when no manifest exists yet (a one-time migration from the old
        # layout). Every candidate must resolve to a real file under bow/ - a
        # manifest entry that is absolute or escapes bow/ is ignored, so a crafted
        # repo can never make the server delete a file elsewhere.
        manifest_path = bow_root / ".bow-manifest.json"
        candidates: set = set()
        if manifest_path.exists():
            try:
                candidates.update(json.loads(manifest_path.read_text()).get("files", []))
            except (ValueError, OSError):
                candidates = set()
        else:
            # First push on this repo: migrate the old category layout once.
            for name in self._LEGACY_DIRS:
                legacy_dir = bow_root / name
                if legacy_dir.is_dir() and not legacy_dir.is_symlink():
                    for path in legacy_dir.rglob("*.md"):
                        candidates.add(path.relative_to(repo_path).as_posix())

        pruned_count = 0
        for rel in candidates:
            if rel in written_rel:
                continue
            path = Path(repo_path) / rel
            if not self._is_within(path, bow_root):
                continue  # absolute / escaping entry - never touch it
            if path.resolve() in keep_paths:
                continue
            if path.is_file() and not path.is_symlink():
                path.unlink()
                pruned_count += 1

        # Record what this push wrote, for the next push's prune - and to mark the
        # one-time legacy migration as done even when this build wrote nothing.
        bow_root.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({"files": sorted(written_rel)}, ensure_ascii=False, indent=2)
        )

        # Drop directories the pruning left empty.
        if bow_root.exists():
            for dir_path in sorted(
                (p for p in bow_root.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                if not any(dir_path.iterdir()):
                    dir_path.rmdir()

        logger.info(f"Push to git: wrote {written_count} file(s), pruned {pruned_count} stale, skipped {skipped_linked} linked, {skipped_no_version} without version, {len(skipped_no_target)} with no remaining target")
        return skipped_no_target

    # ==================== PR Creation ====================

    async def create_pr(
        self,
        repository: GitRepository,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str = "",
    ) -> Optional[str]:
        """
        Create a Pull Request on the Git provider.
        
        Returns the PR URL if successful, None otherwise.
        """
        if not repository.can_create_pr:
            logger.warning("Cannot create PR - no access token configured")
            return None

        provider = repository.provider.lower()
        pat = repository.decrypt_access_token()

        try:
            if provider == 'github':
                return await self._create_github_pr(
                    repository, pat, source_branch, target_branch, title, description
                )
            elif provider == 'gitlab':
                return await self._create_gitlab_pr(
                    repository, pat, source_branch, target_branch, title, description
                )
            elif provider == 'bitbucket':
                return await self._create_bitbucket_pr(
                    repository, pat, source_branch, target_branch, title, description
                )
            else:
                logger.warning(f"PR creation not supported for provider: {provider}")
                return None
        except Exception as e:
            logger.error(f"Failed to create PR: {e}")
            return None

    def _extract_repo_info(self, repo_url: str) -> Tuple[str, str, str]:
        """
        Extract host, owner, and repo name from a git URL.
        
        Returns: (host, owner, repo_name)
        """
        # Handle SSH URLs: git@github.com:owner/repo.git
        ssh_match = re.match(r'git@([^:]+):([^/]+)/(.+?)(?:\.git)?$', repo_url)
        if ssh_match:
            return ssh_match.group(1), ssh_match.group(2), ssh_match.group(3)
        
        # Handle HTTPS URLs: https://github.com/owner/repo.git
        parsed = urlparse(repo_url)
        path_parts = parsed.path.strip('/').split('/')
        if len(path_parts) >= 2:
            owner = path_parts[0]
            repo = path_parts[1].replace('.git', '')
            return parsed.netloc, owner, repo
        
        raise ValueError(f"Could not parse repository URL: {repo_url}")

    async def _create_github_pr(
        self,
        repository: GitRepository,
        pat: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> Optional[str]:
        """Create a GitHub Pull Request."""
        host, owner, repo = self._extract_repo_info(repository.repo_url)
        
        # Use custom_host for GitHub Enterprise, otherwise api.github.com
        if repository.is_self_hosted and repository.custom_host:
            api_base = f"https://{repository.custom_host}/api/v3"
        else:
            api_base = "https://api.github.com"

        url = f"{api_base}/repos/{owner}/{repo}/pulls"
        headers = {
            "Authorization": f"token {pat}",
            "Accept": "application/vnd.github.v3+json",
        }
        payload = {
            "title": title,
            "body": description,
            "head": source_branch,
            "base": target_branch,
        }

        # custom_host is admin-configured: validated + pinned per request.
        async with pinned_async_client(Policy.ADMIN, **tls_kwargs(self._repo_verify_ssl(repository))) as client:
            response = await client.post(url, json=payload, headers=headers)
            if response.status_code == 201:
                return response.json().get("html_url")
            else:
                logger.error(f"GitHub PR creation failed: {response.status_code} - {response.text}")
                return None

    async def _create_gitlab_pr(
        self,
        repository: GitRepository,
        pat: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> Optional[str]:
        """Create a GitLab Merge Request."""
        host, owner, repo = self._extract_repo_info(repository.repo_url)
        
        # Use custom_host for self-hosted GitLab, otherwise gitlab.com
        if repository.is_self_hosted and repository.custom_host:
            api_base = f"https://{repository.custom_host}/api/v4"
        else:
            api_base = "https://gitlab.com/api/v4"

        # GitLab uses URL-encoded project path
        import urllib.parse
        project_path = urllib.parse.quote(f"{owner}/{repo}", safe='')

        url = f"{api_base}/projects/{project_path}/merge_requests"
        headers = {
            "PRIVATE-TOKEN": pat,
        }
        payload = {
            "title": title,
            "description": description,
            "source_branch": source_branch,
            "target_branch": target_branch,
        }

        # custom_host is admin-configured: validated + pinned per request.
        async with pinned_async_client(Policy.ADMIN, **tls_kwargs(self._repo_verify_ssl(repository))) as client:
            response = await client.post(url, json=payload, headers=headers)
            if response.status_code == 201:
                return response.json().get("web_url")
            else:
                logger.error(f"GitLab MR creation failed: {response.status_code} - {response.text}")
                return None

    async def _create_bitbucket_pr(
        self,
        repository: GitRepository,
        pat: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> Optional[str]:
        """Create a Bitbucket Pull Request (Cloud or Server)."""
        host, owner, repo = self._extract_repo_info(repository.repo_url)
        
        is_server = repository.is_self_hosted and repository.custom_host
        
        if is_server:
            # Bitbucket Server API
            api_base = f"https://{repository.custom_host}/rest/api/1.0"
            url = f"{api_base}/projects/{owner}/repos/{repo}/pull-requests"
            headers = {
                "Authorization": f"Bearer {pat}",
                "Content-Type": "application/json",
            }
            payload = {
                "title": title,
                "description": description,
                "fromRef": {"id": f"refs/heads/{source_branch}"},
                "toRef": {"id": f"refs/heads/{target_branch}"},
            }
        else:
            # Bitbucket Cloud API
            api_base = "https://api.bitbucket.org/2.0"
            url = f"{api_base}/repositories/{owner}/{repo}/pullrequests"
            
            # Bitbucket Cloud uses username:app_password
            if repository.access_token_username:
                import base64
                credentials = f"{repository.access_token_username}:{pat}"
                auth_header = base64.b64encode(credentials.encode()).decode()
                headers = {
                    "Authorization": f"Basic {auth_header}",
                    "Content-Type": "application/json",
                }
            else:
                headers = {
                    "Authorization": f"Bearer {pat}",
                    "Content-Type": "application/json",
                }
            
            payload = {
                "title": title,
                "description": description,
                "source": {"branch": {"name": source_branch}},
                "destination": {"branch": {"name": target_branch}},
            }

        # custom_host is admin-configured: validated + pinned per request.
        async with pinned_async_client(Policy.ADMIN, **tls_kwargs(self._repo_verify_ssl(repository))) as client:
            response = await client.post(url, json=payload, headers=headers)
            if response.status_code in (200, 201):
                data = response.json()
                # Bitbucket Cloud uses "links.html.href", Server uses "links.self[0].href"
                if "links" in data:
                    if "html" in data["links"]:
                        return data["links"]["html"]["href"]
                    elif "self" in data["links"]:
                        return data["links"]["self"][0]["href"]
                return None
            else:
                logger.error(f"Bitbucket PR creation failed: {response.status_code} - {response.text}")
                return None

    # ==================== Repository Status ====================

    async def get_repository_status(
        self,
        db: AsyncSession,
        repository_id: str,
        organization: Organization
    ) -> Dict[str, Any]:
        """
        Get comprehensive status of a git repository.
        
        Returns capabilities, last sync info, and configuration status.
        """
        result = await db.execute(
            select(GitRepository).where(
                GitRepository.id == repository_id,
                GitRepository.organization_id == organization.id
            )
        )
        repository = result.scalar_one_or_none()
        if not repository:
            raise HTTPException(status_code=404, detail="Git repository not found")

        return {
            "id": repository.id,
            "provider": repository.provider,
            "branch": repository.branch,
            "status": repository.status,
            "has_ssh_key": repository.has_ssh_key,
            "has_access_token": repository.has_access_token,
            "can_push": repository.can_push,
            "can_create_pr": repository.can_create_pr,
            "write_enabled": repository.write_enabled,
            "is_self_hosted": repository.is_self_hosted,
            "last_synced_at": repository.updated_at.isoformat() if repository.updated_at else None,
        }


# For backwards compatibility - keep the old class name as an alias
GitRepositoryService = GitService

