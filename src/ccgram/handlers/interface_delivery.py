"""Adapter from durable Interface projections to the Telegram delivery queue."""

from __future__ import annotations

import secrets

import structlog

from ..delivery_contract import DeliveryOutcome, DeliveryReceipt
from ..interface_bridge.binding import InterfaceDestination
from ..interface_bridge.projector import DurableProjection, ProjectedItem
from ..telegram_client import TelegramClient
from .messaging_pipeline.message_queue import enqueue_interface_message

logger = structlog.get_logger()


async def enqueue_projected_item(
    client: TelegramClient,
    projection: DurableProjection,
    destination: InterfaceDestination,
    item: ProjectedItem,
) -> None:
    """Queue every part and settle only its exact durable delivery receipt."""
    if not item.parts:
        raise ValueError("projected item has no parts")
    receipts: list[DeliveryReceipt] = []
    for part_index, _part in enumerate(item.parts):
        delivery_id = secrets.token_urlsafe(24)

        def settle(
            outcome: DeliveryOutcome,
            *,
            index: int = part_index,
            receipt_id: str = delivery_id,
        ) -> None:
            if outcome is DeliveryOutcome.DELIVERED:
                try:
                    projection.mark_part_delivered(
                        item, index, delivery_id=receipt_id
                    )
                except (OSError, RuntimeError, ValueError):
                    logger.exception("Interface delivery receipt could not be persisted")

        receipts.append(DeliveryReceipt(on_settle=settle))

    projection.mark_queued(item)
    for part, receipt in zip(item.parts, receipts, strict=True):
        await enqueue_interface_message(
            client,
            user_id=destination.user_id,
            chat_id=destination.chat_id,
            topic_id=destination.topic_id,
            text=part,
            delivery_receipt=receipt,
        )
        receipt.close()
