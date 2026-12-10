import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class SongChart(Base):
    """The annotated tablature of one song (migration ``0042``).

    The chart is the source of truth for tabs, techniques and scoring; the
    MIDI file stays the audio backing. One row per song, ``song_id`` is both
    the primary key and the cascade foreign key, so a song never has two
    published charts and deleting the song removes the chart.

    ``data`` is the validated ``ffchart`` document (see
    :mod:`app.schemas.song_chart`), not a free-form blob: every write goes
    through the schema. ``revision`` is bumped on every save and is echoed in
    ``data["revision"]``.
    """

    __tablename__ = "song_charts"

    song_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("songs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    #: ``guitar_pro`` (imported), ``midi`` (auto-mapped seed) or ``manual``.
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default="manual"
    )
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
