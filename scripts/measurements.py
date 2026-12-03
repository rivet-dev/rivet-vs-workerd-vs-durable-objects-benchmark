"""Validate explicitly selected completed holds without hiding an interrupted run."""

def completed_levels(metadata):
    """The measured levels a report may use.

    A complete run must hold every planned level. An interrupted run needs an
    explicit selection, `accepted_completed_levels`, that is exactly the prefix
    it completed. A run that failed before its first hold selects nothing and
    must say where it failed, in `failure` (`{"level": ..., "reason": ...}`).
    """
    recorded=[stage['actors'] for stage in metadata['stages']]
    planned=metadata.get('workload',{}).get('levels',recorded)
    if metadata['complete']:
        assert recorded, 'No completed measurement windows'
        assert recorded==planned, 'Incomplete configured sweep'
    else:
        selected=metadata.get('accepted_completed_levels')
        assert selected is not None and recorded==selected, 'Interrupted sweeps require an explicit completed-hold selection'
        assert selected or metadata.get('failure'), 'A run with no completed hold must record its failure'
        assert planned[:len(selected)]==selected and len(selected)<len(planned), 'Selection must be the completed prefix of the planned sweep'
    return recorded
