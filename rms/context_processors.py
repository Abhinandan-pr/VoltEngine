from rms.storage import get_storage_mode


def storage_mode_context(request):
    return {"storage_mode": get_storage_mode(request)}
