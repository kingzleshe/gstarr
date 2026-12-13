# Subtitle Translation

Translate source subtitles into missing target languages for Bazarr-managed media.

## Language

**Translation job**:
A request to translate one source subtitle into one target language for a media item.
_Avoid_: Batch (a batch is only part of a translation attempt).

**Job queue**:
The collection of translation jobs awaiting execution, running, deferred for a
later attempt, completed, or failed.

**Translation work files**:
The unfinished subtitle output and recorded translation progress associated with
a translation attempt. They are distinct from a completed target subtitle.

**Checkpoint**:
A recorded position in subtitle translation progress. A checkpoint alone does
not establish that unfinished subtitle output is available for resuming.

**Daily quota pause**:
The period after every configured model has exhausted its daily Gemini quota
during which new translation jobs and retries are blocked; waiting jobs are
failed rather than automatically resumed. Exhausting only one model's quota
pauses that model alone. Each model's pause ends when Gemini resets daily quotas
at midnight Pacific time. The pause follows the models configured now: switching
to a model that still has quota lifts it.

**Fallback model**:
An optional second Gemini model that continues a translation job from its
checkpoint as soon as the primary model is unavailable or has exhausted its own
daily quota. Delayed retries begin only once both models are unavailable, and
each delayed retry starts again on the primary model.

**Unusable output**:
A model response that `gst` cannot use, such as an empty or missing line, a
line-count mismatch, or malformed JSON, repeated until `gst` stops at its
consecutive-error limit. The job retries automatically with a smaller batch,
then on the other configured model, then after delays. It fails only after
every delayed retry has also returned unusable output.

**Queue lifecycle**:
The rules that move a translation job through the job queue, including settling,
recovery, retries, quota pauses, and terminal outcomes.

**Translation attempt**:
One execution of translation work, including its unfinished work files,
checkpoint, partial output, and publication of a completed target subtitle.
