"""Prompt and output schema for the small local review model (one job per call).

The canonical copy lives in jobtracker/review/local.py (used in production); training imports it from
there so training and serving always see exactly the same text. Salary, org and requisition_id are not
part of this model's job.
"""
from jobtracker.review.local import FIELD_ORDER, SYSTEM_PROMPT, output_schema  # noqa: F401
