"""Open the visible local monitoring control panel."""
def monitoring(parameters, player=None, **kwargs):
    if player is None or not hasattr(player, 'show_monitoring'):
        return 'Monitoring controls unavailable; no recording started.'
    player.show_monitoring()
    return ('Opened local monitoring controls. Nothing starts automatically. Camera/microphone/metrics stop when the panel closes. '
            'Continuous screen history has separate owner-authenticated controls and persists until explicitly stopped.')

TOOL = {'name': 'monitoring_controls', 'description': 'Open visible controls for continuous screen history, camera snapshots, microphone recording and system activity. No recording starts automatically. Persistent screen-only recording requires explicit local owner authentication and consent.', 'parameters': {'type': 'OBJECT', 'properties': {}}, 'handler': monitoring}
