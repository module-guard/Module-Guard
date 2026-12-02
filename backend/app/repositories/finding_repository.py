from uuid import UUID

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.models import Finding
from app.models.enums import Severity
from app.schemas.finding import (
    FileCount,
    FindingAggregate,
    FindingCell,
    NormalizedFinding,
    RuleCount,
)


class FindingRepository:
    def __init__(self, session: Session):
        self.session = session

    def add_many(self, scan_id: UUID, findings: list[NormalizedFinding]) -> None:
        self.session.add_all(
            Finding(scan_id=scan_id, **finding.model_dump()) for finding in findings
        )

    def list(
        self,
        scan_id: UUID,
        limit: int,
        offset: int,
        severity: Severity | None = None,
        rule_id: str | None = None,
        resource_type: str | None = None,
        scanner: str | None = None,
        scope: str | None = None,
    ) -> list[Finding]:
        query = select(Finding).where(
            *self._conditions(scan_id, severity, rule_id, resource_type, scanner, scope)
        )
        return list(
            self.session.scalars(
                query.order_by(Finding.created_at.desc(), Finding.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )

    @staticmethod
    def _conditions(
        scan_id: UUID,
        severity: Severity | None,
        rule_id: str | None,
        resource_type: str | None,
        scanner: str | None,
        scope: str | None,
    ) -> list:
        """The filters shared by the list and the aggregate, so the two always agree."""
        conditions = [Finding.scan_id == scan_id]
        for column, value in (
            (Finding.scope, scope),
            (Finding.severity, severity),
            (Finding.rule_id, rule_id),
            (Finding.resource_type, resource_type),
            (Finding.scanner, scanner),
        ):
            if value is not None:
                conditions.append(column == value)
        return conditions

    def aggregate(
        self,
        scan_id: UUID,
        severity: Severity | None = None,
        rule_id: str | None = None,
        resource_type: str | None = None,
        scanner: str | None = None,
        scope: str | None = None,
        max_rules: int = 8,
        max_files: int = 6,
    ) -> FindingAggregate:
        where = self._conditions(scan_id, severity, rule_id, resource_type, scanner, scope)
        session = self.session
        total = int(session.scalar(select(func.count()).select_from(Finding).where(*where)) or 0)
        by_severity = {
            str(level): int(n)
            for level, n in session.execute(
                select(Finding.severity, func.count()).where(*where).group_by(Finding.severity)
            )
        }
        order = list(Severity)  # most severe first
        rank = case(
            *[(Finding.severity == level, len(order) - i) for i, level in enumerate(order)],
            else_=0,
        )
        rule_rows = session.execute(
            select(
                Finding.rule_id,
                func.count(),
                func.count(func.distinct(Finding.resource)),
                func.count(func.distinct(Finding.file_path)),
                func.min(Finding.title),
                func.max(rank),
            )
            .where(*where)
            .group_by(Finding.rule_id)
            .order_by(func.count().desc(), Finding.rule_id)
            .limit(max_rules)
        ).all()
        rules = [
            RuleCount(
                rule_id=name,
                severity=order[len(order) - int(top)] if top else Severity.UNKNOWN,
                title=title or name,
                count=int(n),
                resource_count=int(resources),
                file_count=int(files),
            )
            for name, n, resources, files, title, top in rule_rows
        ]
        file_rows = session.execute(
            select(Finding.file_path, func.count())
            .where(*where)
            .group_by(Finding.file_path)
            .order_by(func.count().desc(), Finding.file_path)
            .limit(max_files)
        ).all()
        files = [FileCount(file_path=path, count=int(n)) for path, n in file_rows]
        rule_count = int(
            session.scalar(select(func.count(func.distinct(Finding.rule_id))).where(*where)) or 0
        )
        named = int(
            session.scalar(select(func.count(func.distinct(Finding.file_path))).where(*where)) or 0
        )
        unnamed = session.scalar(
            select(func.count()).where(*where, Finding.file_path.is_(None)).limit(1)
        )
        file_count = named + (1 if unnamed else 0)
        cells: list[FindingCell] = []
        if rules and files:
            shown_paths = [f.file_path for f in files if f.file_path is not None]
            in_files = Finding.file_path.in_(shown_paths) if shown_paths else None
            if any(f.file_path is None for f in files):
                in_files = (
                    Finding.file_path.is_(None)
                    if in_files is None
                    else or_(in_files, Finding.file_path.is_(None))
                )
            cells = [
                FindingCell(rule_id=name, file_path=path, count=int(n))
                for name, path, n in session.execute(
                    select(Finding.rule_id, Finding.file_path, func.count())
                    .where(*where, Finding.rule_id.in_([r.rule_id for r in rules]), in_files)
                    .group_by(Finding.rule_id, Finding.file_path)
                    .order_by(Finding.rule_id, Finding.file_path)
                )
            ]
        return FindingAggregate(
            total=total,
            by_severity=by_severity,
            rule_count=rule_count,
            file_count=file_count,
            rules=rules,
            files=files,
            cells=cells,
            omitted_rules=max(0, rule_count - len(rules)),
            omitted_files=max(0, file_count - len(files)),
        )
