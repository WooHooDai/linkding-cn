from bookmarks import utils
from bookmarks.models import Bookmark, Toast
from bookmarks.services.search_syntax import search_syntax_payload


def toasts(request):
    user = request.user
    toast_messages = (
        Toast.objects.filter(owner=user, acknowledged=False)
        if user.is_authenticated
        else []
    )
    has_toasts = len(toast_messages) > 0

    return {
        "has_toasts": has_toasts,
        "toast_messages": toast_messages,
    }


def app_version(request):
    return {"app_version": utils.app_version}


def search_syntax(request):
    return {"search_syntax": search_syntax_payload()}


def user_has_shared_bookmarks(request):
    if not request.user.is_authenticated:
        return {"user_has_shared_bookmarks": False}
    return {
        "user_has_shared_bookmarks": Bookmark.objects.filter(
            owner=request.user, shared=True
        ).exists()
    }
