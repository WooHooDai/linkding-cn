from django.http import HttpResponseRedirect
from django.urls import reverse

from bookmarks.models import BookmarkBundle, GlobalSettings, UserProfile
from bookmarks.utils import redirect_with_query


def root(request):
    # 未登录访客的落地页仍由全局设置决定，与个人首页互不影响
    if not request.user.is_authenticated:
        settings = request.global_settings

        if settings.landing_page == GlobalSettings.LANDING_PAGE_SHARED_BOOKMARKS:
            # Retain the query string
            return redirect_with_query(request, reverse("linkding:bookmarks.shared"))

        return redirect_with_query(request, reverse("linkding:bookmarks.index"))

    # 带查询参数的访问是用户显式检索，优先于自定义首页：否则 /?q=xxx 会被
    # 塞进首页过滤器的筛选条件里，用户搜的东西看起来"没生效"
    if request.GET:
        return redirect_with_query(request, reverse("linkding:bookmarks.index"))

    return HttpResponseRedirect(_home_url(request))


def _home_url(request) -> str:
    """把 home_target 解析成既有路由；任何失效配置都回落到全部书签。"""
    profile = request.user_profile
    target = (profile.home_target or "").strip()

    if target == UserProfile.HOME_TARGET_SHARED:
        # 关掉分享后可能残留这个配置，回落到全部书签而不是一个空页面
        if profile.enable_sharing or profile.enable_public_sharing:
            return reverse("linkding:bookmarks.shared")
        return reverse("linkding:bookmarks.index")

    if target == UserProfile.HOME_TARGET_HIGHLIGHTS:
        return reverse("linkding:bookmarks.highlights")

    bundle_id = profile.get_home_bundle_id()
    if (
        bundle_id
        and BookmarkBundle.objects.filter(pk=bundle_id, owner=request.user).exists()
    ):
        # bundle 不是独立路由，就是书签列表上的一个查询参数
        return f"{reverse('linkding:bookmarks.index')}?bundle={bundle_id}"

    return reverse("linkding:bookmarks.index")
