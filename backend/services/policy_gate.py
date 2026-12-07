"""Policy gate: a pure, deterministic rule that decides whether an evaluated intake may be registered by itself
(`auto_register`) or must go to a person (`human_review`). No I/O: the same inputs always give the same decision.

An intake is registered automatically only when every condition of the green path holds. Anything else is reviewed,
including a low or unknown extraction confidence. `reasons` are stable codes (not sentences) so the UI can translate them.
"""
from __future__ import annotations

from typing import Sequence

from core.schemas import IntakeEvaluationResult, PolicyDecision

POLICY_VERSION = "1.1.0"

CONFIDENCE_MIN = 0.90          # extraction confidence: a value written in the document scores 0.9 (GROUNDED_CONFIDENCE)
OCR_CONFIDENCE_MIN = 0.95      # scans are held to a stricter bar than the fields read from them
AMOUNT_LIMIT = 50000.0
AUTO_DOMAINS = ("PAY", "COR")
REVIEW_DOMAINS = ("LEG", "AUD")


def needs_ocr_review(ocr_confidence: float | None) -> bool:
    """A document read from scans is reviewed unless OCR was sure (>= 0.95). No OCR confidence (a digital file, or a
    page re-read by the vision model: that one is `vlm_reread`) means the question does not arise."""
    return ocr_confidence is not None and ocr_confidence < OCR_CONFIDENCE_MIN


def evaluate_policy_gate(
    evaluation: IntakeEvaluationResult,
    extraction_confidence: float | None,
    payroll_warnings: Sequence,
    domain: str,
    monetary_amount: float | None,
    ocr_confidence: float | None = None,
    vlm_reread: bool = False,
) -> PolicyDecision:
    reasons: list[str] = []
    if evaluation.decision != "NO_MATCH":
        reasons.append(f"decision:{evaluation.decision}")
    if evaluation.suggested_priority == "P1":
        reasons.append("priority:P1")
    if domain in REVIEW_DOMAINS:
        reasons.append(f"domain:{domain}")
    elif domain not in AUTO_DOMAINS:
        reasons.append(f"domain:unsupported:{domain}")
    if payroll_warnings:
        reasons.append(f"payroll_warnings:{len(payroll_warnings)}")
    if (monetary_amount or 0.0) > AMOUNT_LIMIT:
        reasons.append("amount:over_limit")
    if extraction_confidence is None or extraction_confidence < CONFIDENCE_MIN:
        reasons.append("confidence:below_threshold")
    ocr_doubt = needs_ocr_review(ocr_confidence)
    if ocr_doubt:       # whatever the fields say: a scan the OCR was unsure of never registers itself
        reasons.append("ocr:below_threshold")
    if vlm_reread:      # nor does a page the vision model re-read, until that reader is calibrated on real documents
        reasons.append("ocr:vlm_reread")
        ocr_doubt = True

    if not reasons:
        return PolicyDecision(path="auto_register", policy_version=POLICY_VERSION, reasons=[],
                              recommended_action="auto_commit")
    return PolicyDecision(path="human_review", policy_version=POLICY_VERSION, reasons=reasons,
                          recommended_action=_recommended_action(evaluation, extraction_confidence, payroll_warnings,
                                                                 ocr_doubt))


def _recommended_action(evaluation: IntakeEvaluationResult, confidence: float | None, payroll_warnings: Sequence,
                        ocr_doubt: bool = False) -> str:
    if payroll_warnings or ocr_doubt or confidence is None or confidence < CONFIDENCE_MIN:
        return "request_correction"       # the data itself is in doubt: fix it before deciding where it goes
    if evaluation.decision == "SIMILAR_FOUND":
        return "link_existing"
    return "open_new_case"
