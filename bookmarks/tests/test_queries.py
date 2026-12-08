import datetime
import operator
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.db.models import QuerySet
from django.test import TestCase
from django.utils import timezone

from bookmarks import queries
from bookmarks.models import BookmarkSearch, UserProfile
from bookmarks.tests.helpers import BookmarkFactoryMixin, random_sentence
from bookmarks.utils import unique


class QueriesTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.profile = self.get_or_create_test_user().profile

    FAVICON_PNG = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 40

    def setup_favicon_cache(self, domains):
        """把 favicon 目录指向临时目录，并为每个域名写入一个真实可用的 png。

        「有没有图标」按磁盘文件判定（渲染与筛选同源），只建 FaviconCache 行
        而没有文件会被判成没有图标。
        """
        from bookmarks.models import FaviconCache
        from bookmarks.services.favicon_domains import invalidate_visible_domains

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        override = self.settings(LD_FAVICON_FOLDER=tmp.name)
        override.enable()
        self.addCleanup(override.disable)

        for domain in domains:
            name = domain.replace(".", "_") + ".png"
            (Path(tmp.name) / name).write_bytes(self.FAVICON_PNG)
            FaviconCache.objects.create(
                domain=domain,
                favicon_file=name,
                status=FaviconCache.STATUS_SUCCESS,
            )
        invalidate_visible_domains()

    def setup_bookmark_search_data(self) -> None:
        tag1 = self.setup_tag(name="tag1")
        tag2 = self.setup_tag(name="tag2")
        self.setup_tag(name="unused_tag1")

        self.other_bookmarks = [
            self.setup_bookmark(),
            self.setup_bookmark(),
            self.setup_bookmark(),
        ]
        self.term1_bookmarks = [
            self.setup_bookmark(url="http://example.com/term1"),
            self.setup_bookmark(title=random_sentence(including_word="term1")),
            self.setup_bookmark(title=random_sentence(including_word="TERM1")),
            self.setup_bookmark(description=random_sentence(including_word="term1")),
            self.setup_bookmark(description=random_sentence(including_word="TERM1")),
            self.setup_bookmark(notes=random_sentence(including_word="term1")),
            self.setup_bookmark(notes=random_sentence(including_word="TERM1")),
        ]
        self.term1_term2_bookmarks = [
            self.setup_bookmark(url="http://example.com/term1/term2"),
            self.setup_bookmark(
                title=random_sentence(including_word="term1"),
                description=random_sentence(including_word="term2"),
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="term1"),
                title=random_sentence(including_word="term2"),
            ),
        ]
        self.tag1_bookmarks = [
            self.setup_bookmark(tags=[tag1]),
            self.setup_bookmark(title=random_sentence(), tags=[tag1]),
            self.setup_bookmark(description=random_sentence(), tags=[tag1]),
        ]
        self.tag1_as_term_bookmarks = [
            self.setup_bookmark(url="http://example.com/tag1"),
            self.setup_bookmark(title=random_sentence(including_word="tag1")),
            self.setup_bookmark(description=random_sentence(including_word="tag1")),
        ]
        self.term1_tag1_bookmarks = [
            self.setup_bookmark(url="http://example.com/term1+t1", tags=[tag1]),
            self.setup_bookmark(
                title=random_sentence(including_word="term1"), tags=[tag1]
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="term1"), tags=[tag1]
            ),
        ]
        self.tag2_bookmarks = [
            self.setup_bookmark(tags=[tag2]),
        ]
        self.tag1_tag2_bookmarks = [
            self.setup_bookmark(tags=[tag1, tag2]),
        ]

    def setup_tag_search_data(self):
        tag1 = self.setup_tag(name="tag1")
        tag2 = self.setup_tag(name="tag2")
        self.setup_tag(name="unused_tag1")

        self.other_bookmarks = [
            self.setup_bookmark(tags=[self.setup_tag()]),
            self.setup_bookmark(tags=[self.setup_tag()]),
            self.setup_bookmark(tags=[self.setup_tag()]),
        ]
        self.term1_bookmarks = [
            self.setup_bookmark(
                url="http://example.com/term1", tags=[self.setup_tag()]
            ),
            self.setup_bookmark(
                title=random_sentence(including_word="term1"), tags=[self.setup_tag()]
            ),
            self.setup_bookmark(
                title=random_sentence(including_word="TERM1"), tags=[self.setup_tag()]
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="term1"),
                tags=[self.setup_tag()],
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="TERM1"),
                tags=[self.setup_tag()],
            ),
            self.setup_bookmark(
                notes=random_sentence(including_word="term1"), tags=[self.setup_tag()]
            ),
            self.setup_bookmark(
                notes=random_sentence(including_word="TERM1"), tags=[self.setup_tag()]
            ),
        ]
        self.term1_term2_bookmarks = [
            self.setup_bookmark(
                url="http://example.com/term1/term2", tags=[self.setup_tag()]
            ),
            self.setup_bookmark(
                title=random_sentence(including_word="term1"),
                description=random_sentence(including_word="term2"),
                tags=[self.setup_tag()],
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="term1"),
                title=random_sentence(including_word="term2"),
                tags=[self.setup_tag()],
            ),
        ]
        self.tag1_bookmarks = [
            self.setup_bookmark(tags=[tag1, self.setup_tag()]),
            self.setup_bookmark(title=random_sentence(), tags=[tag1, self.setup_tag()]),
            self.setup_bookmark(
                description=random_sentence(), tags=[tag1, self.setup_tag()]
            ),
        ]
        self.tag1_as_term_bookmarks = [
            self.setup_bookmark(url="http://example.com/tag1"),
            self.setup_bookmark(title=random_sentence(including_word="tag1")),
            self.setup_bookmark(description=random_sentence(including_word="tag1")),
        ]
        self.term1_tag1_bookmarks = [
            self.setup_bookmark(
                url="http://example.com/term1+t1", tags=[tag1, self.setup_tag()]
            ),
            self.setup_bookmark(
                title=random_sentence(including_word="term1"),
                tags=[tag1, self.setup_tag()],
            ),
            self.setup_bookmark(
                description=random_sentence(including_word="term1"),
                tags=[tag1, self.setup_tag()],
            ),
        ]
        self.tag2_bookmarks = [
            self.setup_bookmark(tags=[tag2, self.setup_tag()]),
        ]
        self.tag1_tag2_bookmarks = [
            self.setup_bookmark(tags=[tag1, tag2, self.setup_tag()]),
        ]

    def assertQueryResult(self, query: QuerySet, item_lists: list[list]):
        expected_items = []
        for item_list in item_lists:
            expected_items = expected_items + item_list

        expected_items = unique(expected_items, operator.attrgetter("id"))

        self.assertCountEqual(list(query), expected_items)

    def test_query_bookmarks_should_return_all_for_empty_query(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(self.user, self.profile, BookmarkSearch(q=""))
        self.assertQueryResult(
            query,
            [
                self.other_bookmarks,
                self.term1_bookmarks,
                self.term1_term2_bookmarks,
                self.tag1_bookmarks,
                self.tag1_as_term_bookmarks,
                self.term1_tag1_bookmarks,
                self.tag2_bookmarks,
                self.tag1_tag2_bookmarks,
            ],
        )

    def test_query_bookmarks_should_search_single_term(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term1")
        )
        self.assertQueryResult(
            query,
            [
                self.term1_bookmarks,
                self.term1_term2_bookmarks,
                self.term1_tag1_bookmarks,
            ],
        )

    def test_query_bookmarks_should_search_multiple_terms(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term2 term1")
        )

        self.assertQueryResult(query, [self.term1_term2_bookmarks])

    def test_query_bookmarks_should_search_single_tag(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#tag1")
        )

        self.assertQueryResult(
            query,
            [self.tag1_bookmarks, self.tag1_tag2_bookmarks, self.term1_tag1_bookmarks],
        )

    def test_query_bookmarks_should_search_multiple_tags(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#tag1 #tag2")
        )

        self.assertQueryResult(query, [self.tag1_tag2_bookmarks])

    def test_query_bookmarks_should_search_multiple_tags_ignoring_casing(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#Tag1 #TAG2")
        )

        self.assertQueryResult(query, [self.tag1_tag2_bookmarks])

    def test_query_bookmarks_should_search_terms_and_tags_combined(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term1 #tag1")
        )

        self.assertQueryResult(query, [self.term1_tag1_bookmarks])

    def test_query_bookmarks_with_bare_field_prefix_should_not_crash(self):
        self.setup_bookmark(title="hello world")

        for field_name in (
            "title",
            "desc",
            "note",
            "url",
            "domain",
            "author",
            "hl",
            "ann",
        ):
            with self.subTest(field=field_name):
                query = queries.query_bookmarks(
                    self.user, self.profile, BookmarkSearch(q=f"{field_name}:")
                )
                self.assertQueryResult(query, [])

    def test_query_bookmarks_should_treat_bare_field_prefix_as_literal_term(self):
        matching_bookmark = self.setup_bookmark(title="title: 前缀示例")
        self.setup_bookmark(title="hello world")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="title:")
        )
        self.assertQueryResult(query, [[matching_bookmark]])

    def test_query_bookmarks_with_parenthesized_field_value(self):
        matching_bookmark = self.setup_bookmark(title="hello world")
        self.setup_bookmark(description="hello world")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="title:(hello world)")
        )
        self.assertQueryResult(query, [[matching_bookmark]])

    def test_query_bookmarks_with_bundle_search_or_expression(self):
        bundle = self.setup_bundle(search="term_A or term_B")
        matching_bookmarks = [
            self.setup_bookmark(title="term_A content"),
            self.setup_bookmark(description="term_B content"),
        ]
        self.setup_bookmark(title="unrelated content")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_in_strict_mode_should_not_search_tags_as_terms(self):
        self.setup_bookmark_search_data()

        self.profile.tag_search = UserProfile.TAG_SEARCH_STRICT
        self.profile.save()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="tag1")
        )
        self.assertQueryResult(query, [self.tag1_as_term_bookmarks])

    def test_query_bookmarks_in_lax_mode_should_search_tags_as_terms(self):
        self.setup_bookmark_search_data()

        self.profile.tag_search = UserProfile.TAG_SEARCH_LAX
        self.profile.save()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="tag1")
        )
        self.assertQueryResult(
            query,
            [
                self.tag1_bookmarks,
                self.tag1_as_term_bookmarks,
                self.tag1_tag2_bookmarks,
                self.term1_tag1_bookmarks,
            ],
        )

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="tag1 term1")
        )
        self.assertQueryResult(
            query,
            [
                self.term1_tag1_bookmarks,
            ],
        )

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="tag1 tag2")
        )
        self.assertQueryResult(
            query,
            [
                self.tag1_tag2_bookmarks,
            ],
        )

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="tag1 #tag2")
        )
        self.assertQueryResult(
            query,
            [
                self.tag1_tag2_bookmarks,
            ],
        )

    def test_query_bookmarks_should_return_no_matches(self):
        self.setup_bookmark_search_data()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term3")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term1 term3")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term1 #tag2")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#tag3")
        )
        self.assertQueryResult(query, [])

        # Unused tag
        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#unused_tag1")
        )
        self.assertQueryResult(query, [])

        # Unused tag combined with tag that is used
        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="#tag1 #unused_tag1")
        )
        self.assertQueryResult(query, [])

        # Unused tag combined with term that is used
        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="term1 #unused_tag1")
        )
        self.assertQueryResult(query, [])

    def test_query_bookmarks_should_not_return_archived_bookmarks(self):
        bookmark1 = self.setup_bookmark()
        bookmark2 = self.setup_bookmark()
        self.setup_bookmark(is_archived=True)
        self.setup_bookmark(is_archived=True)
        self.setup_bookmark(is_archived=True)

        query = queries.query_bookmarks(self.user, self.profile, BookmarkSearch(q=""))

        self.assertQueryResult(query, [[bookmark1, bookmark2]])

    def test_query_archived_bookmarks_should_not_return_unarchived_bookmarks(self):
        bookmark1 = self.setup_bookmark(is_archived=True)
        bookmark2 = self.setup_bookmark(is_archived=True)
        self.setup_bookmark()
        self.setup_bookmark()
        self.setup_bookmark()

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [[bookmark1, bookmark2]])

    def test_query_bookmarks_should_only_return_user_owned_bookmarks(self):
        other_user = self.setup_user()
        owned_bookmarks = [
            self.setup_bookmark(),
            self.setup_bookmark(),
            self.setup_bookmark(),
        ]
        self.setup_bookmark(user=other_user)
        self.setup_bookmark(user=other_user)
        self.setup_bookmark(user=other_user)

        query = queries.query_bookmarks(self.user, self.profile, BookmarkSearch(q=""))

        self.assertQueryResult(query, [owned_bookmarks])

    def test_query_archived_bookmarks_should_only_return_user_owned_bookmarks(self):
        other_user = self.setup_user()
        owned_bookmarks = [
            self.setup_bookmark(is_archived=True),
            self.setup_bookmark(is_archived=True),
            self.setup_bookmark(is_archived=True),
        ]
        self.setup_bookmark(is_archived=True, user=other_user)
        self.setup_bookmark(is_archived=True, user=other_user)
        self.setup_bookmark(is_archived=True, user=other_user)

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [owned_bookmarks])

    def test_query_bookmarks_untagged_should_return_untagged_bookmarks_only(self):
        tag = self.setup_tag()
        untagged_bookmark = self.setup_bookmark()
        self.setup_bookmark(tags=[tag])
        self.setup_bookmark(tags=[tag])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!untagged")
        )
        self.assertCountEqual(list(query), [untagged_bookmark])

    def test_query_bookmarks_untagged_should_be_combinable_with_search_terms(self):
        tag = self.setup_tag()
        untagged_bookmark = self.setup_bookmark(title="term1")
        self.setup_bookmark(title="term2")
        self.setup_bookmark(tags=[tag])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!untagged term1")
        )
        self.assertCountEqual(list(query), [untagged_bookmark])

    def test_query_bookmarks_untagged_should_not_be_combinable_with_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark()
        self.setup_bookmark(tags=[tag])
        self.setup_bookmark(tags=[tag])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q=f"!untagged #{tag.name}")
        )
        self.assertCountEqual(list(query), [])

    def test_query_archived_bookmarks_untagged_should_return_untagged_bookmarks_only(
        self,
    ):
        tag = self.setup_tag()
        untagged_bookmark = self.setup_bookmark(is_archived=True)
        self.setup_bookmark(is_archived=True, tags=[tag])
        self.setup_bookmark(is_archived=True, tags=[tag])

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!untagged")
        )
        self.assertCountEqual(list(query), [untagged_bookmark])

    def test_query_archived_bookmarks_untagged_should_be_combinable_with_search_terms(
        self,
    ):
        tag = self.setup_tag()
        untagged_bookmark = self.setup_bookmark(is_archived=True, title="term1")
        self.setup_bookmark(is_archived=True, title="term2")
        self.setup_bookmark(is_archived=True, tags=[tag])

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!untagged term1")
        )
        self.assertCountEqual(list(query), [untagged_bookmark])

    def test_query_archived_bookmarks_untagged_should_not_be_combinable_with_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark(is_archived=True)
        self.setup_bookmark(is_archived=True, tags=[tag])
        self.setup_bookmark(is_archived=True, tags=[tag])

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q=f"!untagged #{tag.name}")
        )
        self.assertCountEqual(list(query), [])

    def test_query_bookmarks_unread_should_return_unread_bookmarks_only(self):
        unread_bookmarks = self.setup_numbered_bookmarks(5, unread=True)
        read_bookmarks = self.setup_numbered_bookmarks(5, unread=False)

        # Legacy query filter
        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!unread")
        )
        self.assertCountEqual(list(query), unread_bookmarks)

        # Bookmark search filter - off
        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_OFF),
        )
        self.assertCountEqual(list(query), read_bookmarks + unread_bookmarks)

        # Bookmark search filter - yes
        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_YES),
        )
        self.assertCountEqual(list(query), unread_bookmarks)

        # Bookmark search filter - no
        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_NO),
        )
        self.assertCountEqual(list(query), read_bookmarks)

    def test_query_archived_bookmarks_unread_should_return_unread_bookmarks_only(self):
        unread_bookmarks = self.setup_numbered_bookmarks(5, unread=True, archived=True)
        read_bookmarks = self.setup_numbered_bookmarks(5, unread=False, archived=True)

        # Legacy query filter
        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="!unread")
        )
        self.assertCountEqual(list(query), unread_bookmarks)

        # Bookmark search filter - off
        query = queries.query_archived_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_OFF),
        )
        self.assertCountEqual(list(query), read_bookmarks + unread_bookmarks)

        # Bookmark search filter - yes
        query = queries.query_archived_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_YES),
        )
        self.assertCountEqual(list(query), unread_bookmarks)

        # Bookmark search filter - no
        query = queries.query_archived_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_NO),
        )
        self.assertCountEqual(list(query), read_bookmarks)

    def test_query_bookmarks_filter_shared(self):
        unshared_bookmarks = self.setup_numbered_bookmarks(5)
        shared_bookmarks = self.setup_numbered_bookmarks(5, shared=True)

        # Filter is off
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_OFF)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), unshared_bookmarks + shared_bookmarks)

        # Filter for shared
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_SHARED)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), shared_bookmarks)

        # Filter for unshared
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_UNSHARED)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), unshared_bookmarks)

    def test_query_bookmark_tags_should_return_all_tags_for_empty_query(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.other_bookmarks),
                self.get_tags_from_bookmarks(self.term1_bookmarks),
                self.get_tags_from_bookmarks(self.term1_term2_bookmarks),
                self.get_tags_from_bookmarks(self.tag1_bookmarks),
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
                self.get_tags_from_bookmarks(self.tag2_bookmarks),
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_single_term(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term1")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.term1_bookmarks),
                self.get_tags_from_bookmarks(self.term1_term2_bookmarks),
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_multiple_terms(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term2 term1")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.term1_term2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_single_tag(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#tag1")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_bookmarks),
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_multiple_tags(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#tag1 #tag2")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_multiple_tags_ignoring_casing(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#Tag1 #TAG2")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_search_term_and_tag_combined(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term1 #tag1")
        )

        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
            ],
        )

    def test_query_bookmark_tags_in_strict_mode_should_not_search_tags_as_terms(self):
        self.setup_tag_search_data()

        self.profile.tag_search = UserProfile.TAG_SEARCH_STRICT
        self.profile.save()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="tag1")
        )
        self.assertQueryResult(
            query, self.get_tags_from_bookmarks(self.tag1_as_term_bookmarks)
        )

    def test_query_bookmark_tags_in_lax_mode_should_search_tags_as_terms(self):
        self.setup_tag_search_data()

        self.profile.tag_search = UserProfile.TAG_SEARCH_LAX
        self.profile.save()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="tag1")
        )
        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_bookmarks),
                self.get_tags_from_bookmarks(self.tag1_as_term_bookmarks),
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
            ],
        )

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="tag1 term1")
        )
        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.term1_tag1_bookmarks),
            ],
        )

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="tag1 tag2")
        )
        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="tag1 #tag2")
        )
        self.assertQueryResult(
            query,
            [
                self.get_tags_from_bookmarks(self.tag1_tag2_bookmarks),
            ],
        )

    def test_query_bookmark_tags_should_return_no_matches(self):
        self.setup_tag_search_data()

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term3")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term1 term3")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term1 #tag2")
        )
        self.assertQueryResult(query, [])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#tag3")
        )
        self.assertQueryResult(query, [])

        # Unused tag
        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#unused_tag1")
        )
        self.assertQueryResult(query, [])

        # Unused tag combined with tag that is used
        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="#tag1 #unused_tag1")
        )
        self.assertQueryResult(query, [])

        # Unused tag combined with term that is used
        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="term1 #unused_tag1")
        )
        self.assertQueryResult(query, [])

    def test_query_bookmark_tags_should_return_tags_for_unarchived_bookmarks_only(self):
        tag1 = self.setup_tag()
        tag2 = self.setup_tag()
        self.setup_bookmark(tags=[tag1])
        self.setup_bookmark()
        self.setup_bookmark(is_archived=True, tags=[tag2])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [[tag1]])

    def test_query_bookmark_tags_should_return_distinct_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark(tags=[tag])
        self.setup_bookmark(tags=[tag])
        self.setup_bookmark(tags=[tag])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [[tag]])

    def test_query_archived_bookmark_tags_should_return_tags_for_archived_bookmarks_only(
        self,
    ):
        tag1 = self.setup_tag()
        tag2 = self.setup_tag()
        self.setup_bookmark(tags=[tag1])
        self.setup_bookmark()
        self.setup_bookmark(is_archived=True, tags=[tag2])

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [[tag2]])

    def test_query_archived_bookmark_tags_should_return_distinct_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark(is_archived=True, tags=[tag])
        self.setup_bookmark(is_archived=True, tags=[tag])
        self.setup_bookmark(is_archived=True, tags=[tag])

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [[tag]])

    def test_query_bookmark_tags_should_only_return_user_owned_tags(self):
        other_user = self.setup_user()
        owned_bookmarks = [
            self.setup_bookmark(tags=[self.setup_tag()]),
            self.setup_bookmark(tags=[self.setup_tag()]),
            self.setup_bookmark(tags=[self.setup_tag()]),
        ]
        self.setup_bookmark(user=other_user, tags=[self.setup_tag(user=other_user)])
        self.setup_bookmark(user=other_user, tags=[self.setup_tag(user=other_user)])
        self.setup_bookmark(user=other_user, tags=[self.setup_tag(user=other_user)])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [self.get_tags_from_bookmarks(owned_bookmarks)])

    def test_query_archived_bookmark_tags_should_only_return_user_owned_tags(self):
        other_user = self.setup_user()
        owned_bookmarks = [
            self.setup_bookmark(is_archived=True, tags=[self.setup_tag()]),
            self.setup_bookmark(is_archived=True, tags=[self.setup_tag()]),
            self.setup_bookmark(is_archived=True, tags=[self.setup_tag()]),
        ]
        self.setup_bookmark(
            is_archived=True, user=other_user, tags=[self.setup_tag(user=other_user)]
        )
        self.setup_bookmark(
            is_archived=True, user=other_user, tags=[self.setup_tag(user=other_user)]
        )
        self.setup_bookmark(
            is_archived=True, user=other_user, tags=[self.setup_tag(user=other_user)]
        )

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="")
        )

        self.assertQueryResult(query, [self.get_tags_from_bookmarks(owned_bookmarks)])

    def test_query_bookmark_tags_untagged_should_never_return_any_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark()
        self.setup_bookmark(title="term1")
        self.setup_bookmark(title="term1", tags=[tag])
        self.setup_bookmark(tags=[tag])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="!untagged")
        )
        self.assertCountEqual(list(query), [])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="!untagged term1")
        )
        self.assertCountEqual(list(query), [])

        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q=f"!untagged #{tag.name}")
        )
        self.assertCountEqual(list(query), [])

    def test_query_archived_bookmark_tags_untagged_should_never_return_any_tags(self):
        tag = self.setup_tag()
        self.setup_bookmark(is_archived=True)
        self.setup_bookmark(is_archived=True, title="term1")
        self.setup_bookmark(is_archived=True, title="term1", tags=[tag])
        self.setup_bookmark(is_archived=True, tags=[tag])

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="!untagged")
        )
        self.assertCountEqual(list(query), [])

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="!untagged term1")
        )
        self.assertCountEqual(list(query), [])

        query = queries.query_archived_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q=f"!untagged #{tag.name}")
        )
        self.assertCountEqual(list(query), [])

    def test_query_bookmark_tags_filter_unread(self):
        unread_bookmarks = self.setup_numbered_bookmarks(5, unread=True, with_tags=True)
        read_bookmarks = self.setup_numbered_bookmarks(5, unread=False, with_tags=True)
        unread_tags = self.get_tags_from_bookmarks(unread_bookmarks)
        read_tags = self.get_tags_from_bookmarks(read_bookmarks)

        # Legacy query filter
        query = queries.query_bookmark_tags(
            self.user, self.profile, BookmarkSearch(q="!unread")
        )
        self.assertCountEqual(list(query), unread_tags)

        # Bookmark search filter - off
        query = queries.query_bookmark_tags(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_OFF),
        )
        self.assertCountEqual(list(query), read_tags + unread_tags)

        # Bookmark search filter - yes
        query = queries.query_bookmark_tags(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_YES),
        )
        self.assertCountEqual(list(query), unread_tags)

        # Bookmark search filter - no
        query = queries.query_bookmark_tags(
            self.user,
            self.profile,
            BookmarkSearch(unread=BookmarkSearch.FILTER_UNREAD_NO),
        )
        self.assertCountEqual(list(query), read_tags)

    def test_query_bookmark_tags_filter_shared(self):
        unshared_bookmarks = self.setup_numbered_bookmarks(5, with_tags=True)
        shared_bookmarks = self.setup_numbered_bookmarks(5, with_tags=True, shared=True)

        unshared_tags = self.get_tags_from_bookmarks(unshared_bookmarks)
        shared_tags = self.get_tags_from_bookmarks(shared_bookmarks)
        all_tags = unshared_tags + shared_tags

        # Filter is off
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_OFF)
        query = queries.query_bookmark_tags(self.user, self.profile, search)
        self.assertCountEqual(list(query), all_tags)

        # Filter for shared
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_SHARED)
        query = queries.query_bookmark_tags(self.user, self.profile, search)
        self.assertCountEqual(list(query), shared_tags)

        # Filter for unshared
        search = BookmarkSearch(shared=BookmarkSearch.FILTER_SHARED_UNSHARED)
        query = queries.query_bookmark_tags(self.user, self.profile, search)
        self.assertCountEqual(list(query), unshared_tags)

    def test_query_shared_bookmarks(self):
        user1 = self.setup_user(enable_sharing=True)
        user2 = self.setup_user(enable_sharing=True)
        user3 = self.setup_user(enable_sharing=True)
        user4 = self.setup_user(enable_sharing=False)
        tag = self.setup_tag()

        shared_bookmarks = [
            self.setup_bookmark(user=user1, shared=True, title="test title"),
            self.setup_bookmark(user=user2, shared=True),
            self.setup_bookmark(user=user3, shared=True, tags=[tag]),
        ]

        # Unshared bookmarks
        (self.setup_bookmark(user=user1, shared=False, title="test title"),)
        (self.setup_bookmark(user=user2, shared=False),)
        (self.setup_bookmark(user=user3, shared=False, tags=[tag]),)
        (self.setup_bookmark(user=user4, shared=True, tags=[tag]),)

        # Should return shared bookmarks from all users
        query_set = queries.query_shared_bookmarks(
            None, self.profile, BookmarkSearch(q=""), False
        )
        self.assertQueryResult(query_set, [shared_bookmarks])

        # Should respect search query
        query_set = queries.query_shared_bookmarks(
            None, self.profile, BookmarkSearch(q="test title"), False
        )
        self.assertQueryResult(query_set, [[shared_bookmarks[0]]])

        query_set = queries.query_shared_bookmarks(
            None, self.profile, BookmarkSearch(q=f"#{tag.name}"), False
        )
        self.assertQueryResult(query_set, [[shared_bookmarks[2]]])

    def test_query_publicly_shared_bookmarks(self):
        user1 = self.setup_user(enable_sharing=True, enable_public_sharing=True)
        user2 = self.setup_user(enable_sharing=True)

        bookmark1 = self.setup_bookmark(user=user1, shared=True)
        self.setup_bookmark(user=user2, shared=True)

        query_set = queries.query_shared_bookmarks(
            None, self.profile, BookmarkSearch(q=""), True
        )
        self.assertQueryResult(query_set, [[bookmark1]])

    def test_query_shared_bookmark_tags(self):
        user1 = self.setup_user(enable_sharing=True)
        user2 = self.setup_user(enable_sharing=True)
        user3 = self.setup_user(enable_sharing=True)
        user4 = self.setup_user(enable_sharing=False)

        shared_tags = [
            self.setup_tag(user=user1),
            self.setup_tag(user=user2),
            self.setup_tag(user=user3),
        ]

        (self.setup_bookmark(user=user1, shared=True, tags=[shared_tags[0]]),)
        (self.setup_bookmark(user=user2, shared=True, tags=[shared_tags[1]]),)
        (self.setup_bookmark(user=user3, shared=True, tags=[shared_tags[2]]),)

        (
            self.setup_bookmark(
                user=user1, shared=False, tags=[self.setup_tag(user=user1)]
            ),
        )
        (
            self.setup_bookmark(
                user=user2, shared=False, tags=[self.setup_tag(user=user2)]
            ),
        )
        (
            self.setup_bookmark(
                user=user3, shared=False, tags=[self.setup_tag(user=user3)]
            ),
        )
        (
            self.setup_bookmark(
                user=user4, shared=True, tags=[self.setup_tag(user=user4)]
            ),
        )

        query_set = queries.query_shared_bookmark_tags(
            None, self.profile, BookmarkSearch(q=""), False
        )

        self.assertQueryResult(query_set, [shared_tags])

    def test_query_publicly_shared_bookmark_tags(self):
        user1 = self.setup_user(enable_sharing=True, enable_public_sharing=True)
        user2 = self.setup_user(enable_sharing=True)

        tag1 = self.setup_tag(user=user1)
        tag2 = self.setup_tag(user=user2)

        (self.setup_bookmark(user=user1, shared=True, tags=[tag1]),)
        (self.setup_bookmark(user=user2, shared=True, tags=[tag2]),)

        query_set = queries.query_shared_bookmark_tags(
            None, self.profile, BookmarkSearch(q=""), True
        )

        self.assertQueryResult(query_set, [[tag1]])

    def test_query_shared_bookmark_users(self):
        users_with_shared_bookmarks = [
            self.setup_user(enable_sharing=True),
            self.setup_user(enable_sharing=True),
        ]
        users_without_shared_bookmarks = [
            self.setup_user(enable_sharing=True),
            self.setup_user(enable_sharing=True),
            self.setup_user(enable_sharing=False),
        ]

        # Shared bookmarks
        (
            self.setup_bookmark(
                user=users_with_shared_bookmarks[0], shared=True, title="test title"
            ),
        )
        (self.setup_bookmark(user=users_with_shared_bookmarks[1], shared=True),)

        # Unshared bookmarks
        (
            self.setup_bookmark(
                user=users_without_shared_bookmarks[0], shared=False, title="test title"
            ),
        )
        (self.setup_bookmark(user=users_without_shared_bookmarks[1], shared=False),)
        (self.setup_bookmark(user=users_without_shared_bookmarks[2], shared=True),)

        # Should return users with shared bookmarks
        query_set = queries.query_shared_bookmark_users(
            self.profile, BookmarkSearch(q=""), False
        )
        self.assertQueryResult(query_set, [users_with_shared_bookmarks])

        # Should respect search query
        query_set = queries.query_shared_bookmark_users(
            self.profile, BookmarkSearch(q="test title"), False
        )
        self.assertQueryResult(query_set, [[users_with_shared_bookmarks[0]]])

    def test_query_publicly_shared_bookmark_users(self):
        user1 = self.setup_user(enable_sharing=True, enable_public_sharing=True)
        user2 = self.setup_user(enable_sharing=True)

        self.setup_bookmark(user=user1, shared=True)
        self.setup_bookmark(user=user2, shared=True)

        query_set = queries.query_shared_bookmark_users(
            self.profile, BookmarkSearch(q=""), True
        )
        self.assertQueryResult(query_set, [[user1]])

    def test_sorty_by_date_added_asc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_ADDED_ASC)

        bookmarks = [
            self.setup_bookmark(
                added=timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2023, 4, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2022, 5, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2021, 6, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2020, 7, 1, tzinfo=datetime.UTC)
            ),
        ]
        sorted_bookmarks = sorted(bookmarks, key=lambda b: b.date_added)

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_sorty_by_date_added_desc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_ADDED_DESC)

        bookmarks = [
            self.setup_bookmark(
                added=timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2023, 4, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2022, 5, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2021, 6, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                added=timezone.datetime(2020, 7, 1, tzinfo=datetime.UTC)
            ),
        ]
        sorted_bookmarks = sorted(bookmarks, key=lambda b: b.date_added, reverse=True)

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_sort_by_date_modified_asc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_MODIFIED_ASC)

        bookmarks = [
            self.setup_bookmark(
                modified=timezone.datetime(2022, 5, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2020, 7, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2023, 4, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2021, 6, 1, tzinfo=datetime.UTC)
            ),
        ]
        sorted_bookmarks = sorted(bookmarks, key=lambda b: b.date_modified)

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_sort_by_date_modified_desc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_MODIFIED_DESC)

        bookmarks = [
            self.setup_bookmark(
                modified=timezone.datetime(2021, 6, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2023, 4, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2020, 7, 1, tzinfo=datetime.UTC)
            ),
            self.setup_bookmark(
                modified=timezone.datetime(2022, 5, 1, tzinfo=datetime.UTC)
            ),
        ]
        sorted_bookmarks = sorted(
            bookmarks, key=lambda b: b.date_modified, reverse=True
        )

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_sort_by_random(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_RANDOM)

        bookmarks = [
            self.setup_bookmark(title="bookmark1"),
            self.setup_bookmark(title="bookmark2"),
            self.setup_bookmark(title="bookmark3"),
            self.setup_bookmark(title="bookmark4"),
            self.setup_bookmark(title="bookmark5"),
        ]

        query = queries.query_bookmarks(self.user, self.profile, search)
        result_bookmarks = list(query)

        # 验证返回的书签数量正确
        self.assertEqual(len(result_bookmarks), len(bookmarks))

        # 验证所有书签都被返回（内容相同，顺序可能不同）
        self.assertCountEqual(result_bookmarks, bookmarks)

    def setup_title_sort_data(self):
        # lots of combinations to test effective title logic
        bookmarks = [
            self.setup_bookmark(title="a_1_1"),
            self.setup_bookmark(title="A_1_2"),
            self.setup_bookmark(title="b_1_1"),
            self.setup_bookmark(title="B_1_2"),
            self.setup_bookmark(title="", url="https://example.com/a_3_1"),
            self.setup_bookmark(title="", url="https://example.com/A_3_2"),
            self.setup_bookmark(title="", url="https://example.com/b_3_1"),
            self.setup_bookmark(title="", url="https://example.com/B_3_2"),
            self.setup_bookmark(title="a_5_1", url="https://example.com/sort_0_1"),
            self.setup_bookmark(title="A_5_2", url="https://example.com/sort_0_2"),
            self.setup_bookmark(title="b_5_1", url="https://example.com/sort_0_3"),
            self.setup_bookmark(title="B_5_2", url="https://example.com/sort_0_4"),
            self.setup_bookmark(title="", url="https://example.com/sort_0_5"),
            self.setup_bookmark(title="", url="https://example.com/sort_0_6"),
            self.setup_bookmark(title="", url="https://example.com/sort_0_7"),
            self.setup_bookmark(title="", url="https://example.com/sort_0_8"),
        ]
        return bookmarks

    def test_sort_by_title_asc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_TITLE_ASC)

        bookmarks = self.setup_title_sort_data()
        sorted_bookmarks = sorted(bookmarks, key=lambda b: b.resolved_title.lower())

        query = queries.query_bookmarks(self.user, self.profile, search)

        # Use resolved title for comparison as Postgres returns bookmarks with same resolved title in random order
        expected_effective_titles = [b.resolved_title for b in sorted_bookmarks]
        actual_effective_titles = [b.resolved_title for b in query]
        self.assertEqual(expected_effective_titles, actual_effective_titles)

    def test_sort_by_title_desc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_TITLE_DESC)

        bookmarks = self.setup_title_sort_data()
        sorted_bookmarks = sorted(
            bookmarks, key=lambda b: b.resolved_title.lower(), reverse=True
        )

        query = queries.query_bookmarks(self.user, self.profile, search)

        # Use resolved title for comparison as Postgres returns bookmarks with same resolved title in random order
        expected_effective_titles = [b.resolved_title for b in sorted_bookmarks]
        actual_effective_titles = [b.resolved_title for b in query]
        self.assertEqual(expected_effective_titles, actual_effective_titles)

    def test_title_sort_survives_values_projection(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_TITLE_ASC)
        bookmarks = self.setup_title_sort_data()
        expected = sorted(bookmarks, key=lambda bookmark: bookmark.resolved_title.lower())
        query = queries.query_bookmarks(self.user, self.profile, search)

        self.assertEqual(
            list(query.values_list("url", flat=True)),
            [bookmark.url for bookmark in expected],
        )

    def test_query_bookmarks_filter_modified_since(self):
        # Create bookmarks with different modification dates
        older_bookmark = self.setup_bookmark(title="old bookmark")
        recent_bookmark = self.setup_bookmark(title="recent bookmark")

        # Modify date field on bookmark directly to test modified_since
        older_bookmark.date_modified = timezone.datetime(
            2025, 1, 1, tzinfo=datetime.UTC
        )
        older_bookmark.save()
        recent_bookmark.date_modified = timezone.datetime(
            2025, 5, 15, tzinfo=datetime.UTC
        )
        recent_bookmark.save()

        # Test with date between the two bookmarks
        search = BookmarkSearch(modified_since="2025-03-01T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [recent_bookmark])

        # Test with date before both bookmarks
        search = BookmarkSearch(modified_since="2024-12-31T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # Test with date after both bookmarks
        search = BookmarkSearch(modified_since="2025-05-16T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [])

        # Test with no modified_since - should return all bookmarks
        search = BookmarkSearch()
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # Test with invalid date format - should be ignored
        search = BookmarkSearch(modified_since="invalid-date")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

    def test_query_bookmarks_filter_added_since(self):
        # Create bookmarks with different dates
        older_bookmark = self.setup_bookmark(
            title="old bookmark",
            added=timezone.datetime(2025, 1, 1, tzinfo=datetime.UTC),
        )
        recent_bookmark = self.setup_bookmark(
            title="recent bookmark",
            added=timezone.datetime(2025, 5, 15, tzinfo=datetime.UTC),
        )

        # Test with date between the two bookmarks
        search = BookmarkSearch(added_since="2025-03-01T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [recent_bookmark])

        # Test with date before both bookmarks
        search = BookmarkSearch(added_since="2024-12-31T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # Test with date after both bookmarks
        search = BookmarkSearch(added_since="2025-05-16T00:00:00Z")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [])

        # Test with no added_since - should return all bookmarks
        search = BookmarkSearch()
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # Test with invalid date format - should be ignored
        search = BookmarkSearch(added_since="invalid-date")
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

    def test_query_bookmarks_with_bundle_search_terms(self):
        bundle = self.setup_bundle(search="search_term_A search_term_B")

        matching_bookmarks = [
            self.setup_bookmark(
                title="search_term_A content", description="search_term_B also here"
            ),
            self.setup_bookmark(url="http://example.com/search_term_A/search_term_B"),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(title="search_term_A only")
        self.setup_bookmark(description="search_term_B only")
        self.setup_bookmark(title="unrelated content")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_search_and_bundle_search_terms(self):
        bundle = self.setup_bundle(search="bundle_term_B")
        search = BookmarkSearch(q="search_term_A", bundle=bundle)

        matching_bookmarks = [
            self.setup_bookmark(
                title="search_term_A content", description="bundle_term_B also here"
            )
        ]

        # Bookmarks that should not match
        self.setup_bookmark(title="search_term_A only")
        self.setup_bookmark(description="bundle_term_B only")
        self.setup_bookmark(title="unrelated content")

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_bundle_any_tags(self):
        bundle = self.setup_bundle(any_tags="bundleTag1 bundleTag2")

        tag1 = self.setup_tag(name="bundleTag1")
        tag2 = self.setup_tag(name="bundleTag2")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [
            self.setup_bookmark(tags=[tag1]),
            self.setup_bookmark(tags=[tag2]),
            self.setup_bookmark(tags=[tag1, tag2]),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(tags=[other_tag])
        self.setup_bookmark()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_search_tags_and_bundle_any_tags(self):
        bundle = self.setup_bundle(any_tags="bundleTagA bundleTagB")
        search = BookmarkSearch(q="#searchTag1 #searchTag2", bundle=bundle)

        search_tag1 = self.setup_tag(name="searchTag1")
        search_tag2 = self.setup_tag(name="searchTag2")
        bundle_tag_a = self.setup_tag(name="bundleTagA")
        bundle_tag_b = self.setup_tag(name="bundleTagB")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [
            self.setup_bookmark(tags=[search_tag1, search_tag2, bundle_tag_a]),
            self.setup_bookmark(tags=[search_tag1, search_tag2, bundle_tag_b]),
            self.setup_bookmark(
                tags=[search_tag1, search_tag2, bundle_tag_a, bundle_tag_b]
            ),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(tags=[search_tag1, search_tag2, other_tag])
        self.setup_bookmark(tags=[search_tag1, search_tag2])
        self.setup_bookmark(tags=[search_tag1, bundle_tag_a])
        self.setup_bookmark(tags=[search_tag2, bundle_tag_b])
        self.setup_bookmark(tags=[bundle_tag_a])
        self.setup_bookmark(tags=[bundle_tag_b])
        self.setup_bookmark(tags=[bundle_tag_a, bundle_tag_b])
        self.setup_bookmark(tags=[other_tag])
        self.setup_bookmark()

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_bundle_all_tags(self):
        bundle = self.setup_bundle(all_tags="bundleTag1 bundleTag2")

        tag1 = self.setup_tag(name="bundleTag1")
        tag2 = self.setup_tag(name="bundleTag2")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [self.setup_bookmark(tags=[tag1, tag2])]

        # Bookmarks that should not match
        self.setup_bookmark(tags=[tag1])
        self.setup_bookmark(tags=[tag2])
        self.setup_bookmark(tags=[tag1, other_tag])
        self.setup_bookmark(tags=[other_tag])
        self.setup_bookmark()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_search_tags_and_bundle_all_tags(self):
        bundle = self.setup_bundle(all_tags="bundleTagA bundleTagB")
        search = BookmarkSearch(q="#searchTag1 #searchTag2", bundle=bundle)

        search_tag1 = self.setup_tag(name="searchTag1")
        search_tag2 = self.setup_tag(name="searchTag2")
        bundle_tag_a = self.setup_tag(name="bundleTagA")
        bundle_tag_b = self.setup_tag(name="bundleTagB")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [
            self.setup_bookmark(
                tags=[search_tag1, search_tag2, bundle_tag_a, bundle_tag_b]
            )
        ]

        # Bookmarks that should not match
        self.setup_bookmark(tags=[search_tag1, search_tag2, bundle_tag_a])
        self.setup_bookmark(tags=[search_tag1, bundle_tag_a, bundle_tag_b])
        self.setup_bookmark(tags=[search_tag1, search_tag2])
        self.setup_bookmark(tags=[bundle_tag_a, bundle_tag_b])
        self.setup_bookmark(tags=[search_tag1, bundle_tag_a])
        self.setup_bookmark(tags=[other_tag])
        self.setup_bookmark()

        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_bundle_excluded_tags(self):
        bundle = self.setup_bundle(excluded_tags="excludeTag1 excludeTag2")

        exclude_tag1 = self.setup_tag(name="excludeTag1")
        exclude_tag2 = self.setup_tag(name="excludeTag2")
        keep_tag = self.setup_tag(name="keepTag")
        keep_other_tag = self.setup_tag(name="keepOtherTag")

        matching_bookmarks = [
            self.setup_bookmark(tags=[keep_tag]),
            self.setup_bookmark(tags=[keep_other_tag]),
            self.setup_bookmark(tags=[keep_tag, keep_other_tag]),
            self.setup_bookmark(),
        ]

        # Bookmarks that should not be returned
        self.setup_bookmark(tags=[exclude_tag1])
        self.setup_bookmark(tags=[exclude_tag2])
        self.setup_bookmark(tags=[exclude_tag1, keep_tag])
        self.setup_bookmark(tags=[exclude_tag2, keep_tag])
        self.setup_bookmark(tags=[exclude_tag1, exclude_tag2])
        self.setup_bookmark(tags=[exclude_tag1, exclude_tag2, keep_tag])

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_bundle_combined_tags(self):
        bundle = self.setup_bundle(
            any_tags="anyTagA anyTagB",
            all_tags="allTag1 allTag2",
            excluded_tags="excludedTag",
        )

        any_tag_a = self.setup_tag(name="anyTagA")
        any_tag_b = self.setup_tag(name="anyTagB")
        all_tag_1 = self.setup_tag(name="allTag1")
        all_tag_2 = self.setup_tag(name="allTag2")
        other_tag = self.setup_tag(name="otherTag")
        excluded_tag = self.setup_tag(name="excludedTag")

        matching_bookmarks = [
            self.setup_bookmark(tags=[any_tag_a, all_tag_1, all_tag_2]),
            self.setup_bookmark(tags=[any_tag_b, all_tag_1, all_tag_2]),
            self.setup_bookmark(tags=[any_tag_a, any_tag_b, all_tag_1, all_tag_2]),
            self.setup_bookmark(tags=[any_tag_a, all_tag_1, all_tag_2, other_tag]),
            self.setup_bookmark(tags=[any_tag_b, all_tag_1, all_tag_2, other_tag]),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(tags=[any_tag_a, all_tag_1])
        self.setup_bookmark(tags=[any_tag_b, all_tag_2])
        self.setup_bookmark(tags=[any_tag_a, any_tag_b, all_tag_1])
        self.setup_bookmark(tags=[all_tag_1, all_tag_2])
        self.setup_bookmark(tags=[all_tag_1, all_tag_2, other_tag])
        self.setup_bookmark(tags=[any_tag_a])
        self.setup_bookmark(tags=[any_tag_b])
        self.setup_bookmark(tags=[all_tag_1])
        self.setup_bookmark(tags=[all_tag_2])
        self.setup_bookmark(tags=[any_tag_a, all_tag_1, all_tag_2, excluded_tag])
        self.setup_bookmark(tags=[any_tag_b, all_tag_1, all_tag_2, excluded_tag])
        self.setup_bookmark(tags=[other_tag])
        self.setup_bookmark()

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_archived_bookmarks_with_bundle(self):
        bundle = self.setup_bundle(any_tags="bundleTag1 bundleTag2")

        tag1 = self.setup_tag(name="bundleTag1")
        tag2 = self.setup_tag(name="bundleTag2")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [
            self.setup_bookmark(is_archived=True, tags=[tag1]),
            self.setup_bookmark(is_archived=True, tags=[tag2]),
            self.setup_bookmark(is_archived=True, tags=[tag1, tag2]),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(is_archived=True, tags=[other_tag])
        self.setup_bookmark(is_archived=True)
        (self.setup_bookmark(tags=[tag1]),)
        (self.setup_bookmark(tags=[tag2]),)
        (self.setup_bookmark(tags=[tag1, tag2]),)

        query = queries.query_archived_bookmarks(
            self.user, self.profile, BookmarkSearch(q="", bundle=bundle)
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_shared_bookmarks_with_bundle(self):
        user1 = self.setup_user(enable_sharing=True)
        user2 = self.setup_user(enable_sharing=True)

        bundle = self.setup_bundle(any_tags="bundleTag1 bundleTag2")

        tag1 = self.setup_tag(name="bundleTag1")
        tag2 = self.setup_tag(name="bundleTag2")
        other_tag = self.setup_tag(name="otherTag")

        matching_bookmarks = [
            self.setup_bookmark(user=user1, shared=True, tags=[tag1]),
            self.setup_bookmark(user=user2, shared=True, tags=[tag2]),
            self.setup_bookmark(user=user1, shared=True, tags=[tag1, tag2]),
        ]

        # Bookmarks that should not match
        self.setup_bookmark(user=user1, shared=True, tags=[other_tag])
        self.setup_bookmark(user=user2, shared=True)
        (self.setup_bookmark(user=user1, shared=False, tags=[tag1]),)
        (self.setup_bookmark(user=user2, shared=False, tags=[tag2]),)
        (self.setup_bookmark(user=user1, shared=False, tags=[tag1, tag2]),)

        query = queries.query_shared_bookmarks(
            None, self.profile, BookmarkSearch(q="", bundle=bundle), False
        )
        self.assertQueryResult(query, [matching_bookmarks])

    def test_query_bookmarks_with_bundle_tagged_filter(self):
        # 创建有标签和无标签的书签
        tag1 = self.setup_tag(name="tag1")
        tag2 = self.setup_tag(name="tag2")

        tagged_bookmarks = [
            self.setup_bookmark(tags=[tag1]),
            self.setup_bookmark(tags=[tag2]),
            self.setup_bookmark(tags=[tag1, tag2]),
        ]

        untagged_bookmarks = [
            self.setup_bookmark(),
            self.setup_bookmark(),
        ]

        # 测试 bundle 的 tagged 筛选 - 有标签
        bundle = self.setup_bundle()
        bundle.search_params = {"tagged": BookmarkSearch.FILTER_TAGGED_TAGGED}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [tagged_bookmarks])

        # 测试 bundle 的 tagged 筛选 - 无标签
        bundle.search_params = {"tagged": BookmarkSearch.FILTER_TAGGED_UNTAGGED}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [untagged_bookmarks])

        # 测试 bundle 的 tagged 筛选 - 关闭（默认）
        bundle.search_params = {"tagged": BookmarkSearch.FILTER_TAGGED_OFF}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [tagged_bookmarks + untagged_bookmarks])

    def test_query_bookmarks_with_bundle_tagged_filter_and_other_filters(self):
        # 创建有标签和无标签的书签，部分设为未读
        tag1 = self.setup_tag(name="tag1")

        tagged_unread_bookmarks = [
            self.setup_bookmark(tags=[tag1], unread=True),
            self.setup_bookmark(tags=[tag1], unread=True),
        ]

        [
            self.setup_bookmark(tags=[tag1], unread=False),
        ]

        [
            self.setup_bookmark(unread=True),
        ]

        untagged_read_bookmarks = [
            self.setup_bookmark(unread=False),
        ]

        # 测试 bundle 的 tagged 筛选与未读筛选组合 - 有标签且未读
        bundle = self.setup_bundle()
        bundle.search_params = {
            "tagged": BookmarkSearch.FILTER_TAGGED_TAGGED,
            "unread": BookmarkSearch.FILTER_UNREAD_YES,
        }
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [tagged_unread_bookmarks])

        # 测试 bundle 的 tagged 筛选与未读筛选组合 - 无标签且已读
        bundle.search_params = {
            "tagged": BookmarkSearch.FILTER_TAGGED_UNTAGGED,
            "unread": BookmarkSearch.FILTER_UNREAD_NO,
        }
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [untagged_read_bookmarks])

    def test_query_bookmarks_with_bundle_snapshot_filter(self):
        with_snapshot = self.setup_bookmark(title="With HTML snapshot")
        snapshot = self.setup_asset(bookmark=with_snapshot)
        with_snapshot.latest_snapshot = snapshot
        with_snapshot.save(update_fields=["latest_snapshot"])

        without_snapshot = self.setup_bookmark(title="Without HTML snapshot")

        bundle = self.setup_bundle()
        bundle.search_params = {"snapshot": BookmarkSearch.FILTER_ASSET_YES}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[with_snapshot]])

        bundle.search_params = {"snapshot": BookmarkSearch.FILTER_ASSET_NO}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[without_snapshot]])

    def test_query_bookmarks_with_bundle_preview_image_filter(self):
        local_preview = self.setup_bookmark(
            title="Local preview",
            preview_image_file="preview-local.png",
        )
        remote_preview = self.setup_bookmark(title="Remote preview")
        remote_preview.preview_image_remote_url = (
            "https://example.com/preview-remote.png"
        )
        remote_preview.save(update_fields=["preview_image_remote_url"])
        no_preview = self.setup_bookmark(title="No preview")

        bundle = self.setup_bundle()
        bundle.search_params = {"preview_image": BookmarkSearch.FILTER_ASSET_YES}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[local_preview, remote_preview]])

        bundle.search_params = {"preview_image": BookmarkSearch.FILTER_ASSET_NO}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[no_preview]])

    def test_query_bookmarks_with_bundle_favicon_filter(self):
        with_favicon = self.setup_bookmark(
            title="With favicon",
            url="https://fav-domain.com/page",
        )
        without_favicon = self.setup_bookmark(title="Without favicon")
        self.setup_favicon_cache(["fav-domain.com"])

        bundle = self.setup_bundle()
        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_YES}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[with_favicon]])

        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_NO}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[without_favicon]])

    def test_query_bookmarks_favicon_filter_follows_render_normalization(self):
        """别名与子域名都要按渲染时同一个归一函数判定。"""
        self.setup_favicon_cache(["xhslink.com"])
        alias = self.setup_bookmark(title="Alias", url="https://xhslink.cn/note")
        alias_subdomain = self.setup_bookmark(
            title="Alias subdomain", url="https://m.xhslink.cn/note"
        )
        target_subdomain = self.setup_bookmark(
            title="Target subdomain", url="https://m.xhslink.com/note"
        )
        unrelated = self.setup_bookmark(title="Unrelated", url="https://example.com/x")

        self.profile.custom_domain_root = "xhslink.cn -> xhslink.com"
        self.profile.save()

        bundle = self.setup_bundle()
        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_YES}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[alias, alias_subdomain, target_subdomain]])

        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_NO}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[unrelated]])

    def test_query_bookmarks_favicon_filter_ignores_non_canonical_cache_rows(self):
        """缓存里的非规范域名行不被渲染用到，不能据此判成「有图标」。"""
        self.setup_favicon_cache(["cfr43oytcy.feishu.cn"])
        self.profile.custom_domain_root = "feishu.cn"
        self.profile.save()

        bookmark = self.setup_bookmark(
            title="Feishu doc", url="https://cfr43oytcy.feishu.cn/docx/1"
        )

        bundle = self.setup_bundle()
        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_YES}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[]])

        bundle.search_params = {"favicon": BookmarkSearch.FILTER_ASSET_NO}
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[bookmark]])

    def test_query_bookmarks_with_bundle_asset_filters_and_unread_filter(self):
        self.setup_favicon_cache(["example.com"])
        matching = self.setup_bookmark(
            title="Needs review",
            unread=True,
            preview_image_file="preview.png",
        )
        snapshot = self.setup_asset(bookmark=matching)
        matching.latest_snapshot = snapshot
        matching.save(update_fields=["latest_snapshot"])

        wrong_unread = self.setup_bookmark(
            title="Read item",
            unread=False,
            preview_image_file="preview.png",
        )
        snapshot = self.setup_asset(bookmark=wrong_unread)
        wrong_unread.latest_snapshot = snapshot
        wrong_unread.save(update_fields=["latest_snapshot"])

        self.setup_bookmark(
            title="Missing snapshot",
            unread=True,
            preview_image_file="preview.png",
        )

        bundle = self.setup_bundle()
        bundle.search_params = {
            "snapshot": BookmarkSearch.FILTER_ASSET_YES,
            "preview_image": BookmarkSearch.FILTER_ASSET_YES,
            "favicon": BookmarkSearch.FILTER_ASSET_YES,
            "unread": BookmarkSearch.FILTER_UNREAD_YES,
        }
        bundle.save()

        search = BookmarkSearch(q="", bundle=bundle)
        query = queries.query_bookmarks(self.user, self.profile, search)
        self.assertQueryResult(query, [[matching]])

    def test_sort_by_deleted_asc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_DELETED_ASC)

        # 创建已删除的书签
        bookmark1 = self.setup_bookmark()
        bookmark1.is_deleted = True
        bookmark1.date_deleted = timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        bookmark1.save()

        bookmark2 = self.setup_bookmark()
        bookmark2.is_deleted = True
        bookmark2.date_deleted = timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
        bookmark2.save()

        bookmark3 = self.setup_bookmark()
        bookmark3.is_deleted = True
        bookmark3.date_deleted = timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
        bookmark3.save()

        sorted_bookmarks = sorted(
            [bookmark1, bookmark2, bookmark3], key=lambda b: b.date_deleted
        )

        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_sort_by_deleted_desc(self):
        search = BookmarkSearch(sort=BookmarkSearch.SORT_DELETED_DESC)

        # 创建已删除的书签
        bookmark1 = self.setup_bookmark()
        bookmark1.is_deleted = True
        bookmark1.date_deleted = timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        bookmark1.save()

        bookmark2 = self.setup_bookmark()
        bookmark2.is_deleted = True
        bookmark2.date_deleted = timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
        bookmark2.save()

        bookmark3 = self.setup_bookmark()
        bookmark3.is_deleted = True
        bookmark3.date_deleted = timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
        bookmark3.save()

        sorted_bookmarks = sorted(
            [bookmark1, bookmark2, bookmark3],
            key=lambda b: b.date_deleted,
            reverse=True,
        )

        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertEqual(list(query), sorted_bookmarks)

    def test_query_trashed_bookmarks_excludes_pending_purge(self):
        search = BookmarkSearch()
        tag = self.setup_tag()
        bookmark = self.setup_bookmark(tags=[tag])
        bookmark.is_deleted = True
        bookmark.purge_after = timezone.now() + datetime.timedelta(seconds=10)
        bookmark.save()

        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertNotIn(bookmark, list(query))

        # 标签筛选栏不能统计到已看不见的行
        tag_query = queries.query_trashed_bookmark_tags(
            self.user, self.profile, search
        )
        self.assertNotIn(tag, list(tag_query))

    def test_query_trashed_bookmarks_filter_deleted_since(self):
        # 创建已删除的书签
        older_bookmark = self.setup_bookmark()
        older_bookmark.is_deleted = True
        older_bookmark.date_deleted = timezone.datetime(2025, 1, 1, tzinfo=datetime.UTC)
        older_bookmark.save()

        recent_bookmark = self.setup_bookmark()
        recent_bookmark.is_deleted = True
        recent_bookmark.date_deleted = timezone.datetime(
            2025, 5, 15, tzinfo=datetime.UTC
        )
        recent_bookmark.save()

        # 测试日期在两个书签之间
        search = BookmarkSearch(deleted_since="2025-03-01T00:00:00Z")
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [recent_bookmark])

        # 测试日期在两个书签之前
        search = BookmarkSearch(deleted_since="2024-12-31T00:00:00Z")
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # 测试日期在两个书签之后
        search = BookmarkSearch(deleted_since="2025-05-16T00:00:00Z")
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [])

        # 测试没有deleted_since - 应该返回所有已删除的书签
        search = BookmarkSearch()
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

        # 测试无效日期格式 - 应该被忽略
        search = BookmarkSearch(deleted_since="invalid-date")
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [older_bookmark, recent_bookmark])

    def test_query_trashed_bookmarks_filter_by_deleted_date_range(self):
        # 创建已删除的书签
        bookmark1 = self.setup_bookmark()
        bookmark1.is_deleted = True
        bookmark1.date_deleted = timezone.datetime(2025, 1, 15, tzinfo=datetime.UTC)
        bookmark1.save()

        bookmark2 = self.setup_bookmark()
        bookmark2.is_deleted = True
        bookmark2.date_deleted = timezone.datetime(2025, 2, 15, tzinfo=datetime.UTC)
        bookmark2.save()

        bookmark3 = self.setup_bookmark()
        bookmark3.is_deleted = True
        bookmark3.date_deleted = timezone.datetime(2025, 3, 15, tzinfo=datetime.UTC)
        bookmark3.save()

        # 测试删除日期范围筛选
        search = BookmarkSearch(
            date_filter_by=BookmarkSearch.FILTER_DATE_BY_DELETED,
            date_filter_start="2025-02-01",
            date_filter_end="2025-03-01",
        )
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        self.assertCountEqual(list(query), [bookmark2])

    def test_create_trash_search_default_sort(self):
        """测试回收站搜索默认按删除时间降序"""
        # 创建已删除的书签
        bookmark1 = self.setup_bookmark()
        bookmark1.is_deleted = True
        bookmark1.date_deleted = timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        bookmark1.save()

        bookmark2 = self.setup_bookmark()
        bookmark2.is_deleted = True
        bookmark2.date_deleted = timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
        bookmark2.save()

        bookmark3 = self.setup_bookmark()
        bookmark3.is_deleted = True
        bookmark3.date_deleted = timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
        bookmark3.save()

        # 设置用户的回收站搜索偏好为空，模拟首次访问
        self.profile.trash_search_preferences = {}
        self.profile.save()

        # 使用标准的from_request方式，不指定排序
        search = BookmarkSearch.from_request(
            None, {}, self.profile.trash_search_preferences
        )

        # 验证默认排序是添加时间降序（BookmarkSearch的默认值）
        self.assertEqual(search.sort, BookmarkSearch.SORT_ADDED_DESC)

        # 验证查询结果按添加时间降序排列
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        expected_order = [bookmark3, bookmark2, bookmark1]  # 最新的添加时间在前
        self.assertEqual(list(query), expected_order)

    def test_trash_search_preferences(self):
        """测试回收站搜索偏好设置"""
        # 设置用户的回收站搜索偏好
        self.profile.trash_search_preferences = {
            "sort": BookmarkSearch.SORT_DELETED_ASC,
            "shared": BookmarkSearch.FILTER_SHARED_SHARED,
            "unread": BookmarkSearch.FILTER_UNREAD_YES,
        }
        self.profile.save()

        # 创建已删除的书签
        bookmark1 = self.setup_bookmark()
        bookmark1.is_deleted = True
        bookmark1.date_deleted = timezone.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        bookmark1.shared = True
        bookmark1.unread = True
        bookmark1.save()

        bookmark2 = self.setup_bookmark()
        bookmark2.is_deleted = True
        bookmark2.date_deleted = timezone.datetime(2021, 2, 1, tzinfo=datetime.UTC)
        bookmark2.shared = True
        bookmark2.unread = True
        bookmark2.save()

        bookmark3 = self.setup_bookmark()
        bookmark3.is_deleted = True
        bookmark3.date_deleted = timezone.datetime(2022, 3, 1, tzinfo=datetime.UTC)
        bookmark3.shared = True
        bookmark3.unread = True
        bookmark3.save()

        # 使用标准的from_request方式
        search = BookmarkSearch.from_request(
            None, {}, self.profile.trash_search_preferences
        )

        # 验证使用了用户的偏好设置：面板不再写筛选偏好，只剩排序生效
        self.assertEqual(search.sort, BookmarkSearch.SORT_DELETED_ASC)
        self.assertEqual(search.shared, BookmarkSearch.FILTER_SHARED_OFF)
        self.assertEqual(search.unread, BookmarkSearch.FILTER_UNREAD_OFF)

        # 验证查询结果按删除时间升序排列
        query = queries.query_trashed_bookmarks(self.user, self.profile, search)
        expected_order = [bookmark1, bookmark2, bookmark3]  # 最早的删除时间在前
        self.assertEqual(list(query), expected_order)

    def test_bookmark_search_form_choices_for_different_modes(self):
        """测试不同模式下搜索表单的选项"""
        from django.test import RequestFactory

        from bookmarks.templatetags.bookmarks import bookmark_search

        # 创建测试请求
        factory = RequestFactory()
        request = factory.get("/")
        request.user = self.user

        # 创建搜索对象
        search = BookmarkSearch()

        # 测试trash模式 - 应该包含删除相关选项
        context = {"request": request}
        result = bookmark_search(context, search, mode="trash")
        preferences_form = result["preferences_form"]

        sort_choices = [choice[0] for choice in preferences_form.fields["sort"].choices]
        date_filter_choices = [
            choice[0] for choice in preferences_form.fields["date_filter_by"].choices
        ]

        self.assertIn("deleted_asc", sort_choices)
        self.assertIn("deleted_desc", sort_choices)
        self.assertIn("deleted", date_filter_choices)

        # 测试非trash模式 - 应该不包含删除相关选项
        result = bookmark_search(context, search, mode="")
        preferences_form = result["preferences_form"]

        sort_choices = [choice[0] for choice in preferences_form.fields["sort"].choices]
        date_filter_choices = [
            choice[0] for choice in preferences_form.fields["date_filter_by"].choices
        ]

        self.assertNotIn("deleted_asc", sort_choices)
        self.assertNotIn("deleted_desc", sort_choices)
        self.assertNotIn("deleted", date_filter_choices)

    # 兼容模式默认停用，以下用例覆盖保留下来的旧引擎实现，按需手动打开总开关
    @patch("bookmarks.models.LEGACY_SEARCH_ENABLED", True)
    def test_field_search_title_with_parentheses(self):
        """title:(...) 仅匹配标题，不匹配描述/笔记/URL (legacy search mode)"""
        self.profile.legacy_search = True
        self.profile.save()
        bm_title = self.setup_bookmark(title="你好世界")
        self.setup_bookmark(description="你好世界")
        self.setup_bookmark(notes="你好世界")
        self.setup_bookmark(url="https://example.com/你好世界")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="title:(你好世界)")
        )
        self.assertCountEqual(list(query), [bm_title])

    @patch("bookmarks.models.LEGACY_SEARCH_ENABLED", True)
    def test_field_search_desc_and_note_with_parentheses(self):
        """desc:(...) 与 note:(...) 生效 (legacy search mode)"""
        self.profile.legacy_search = True
        self.profile.save()
        bm_desc = self.setup_bookmark(description="foo bar")
        bm_notes = self.setup_bookmark(notes="baz qux")
        self.setup_bookmark(title="foo bar")
        self.setup_bookmark(url="https://example.com/baz qux")

        query1 = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="desc:(foo bar)")
        )
        self.assertCountEqual(list(query1), [bm_desc])

        query2 = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="note:(baz qux)")
        )
        self.assertCountEqual(list(query2), [bm_notes])

    def test_field_search_note_in_new_mode(self):
        """note:(...) 仅匹配笔记，不匹配标题/描述/URL (new search mode)"""
        bm_note = self.setup_bookmark(notes="foo bar")
        self.setup_bookmark(title="foo bar")
        self.setup_bookmark(description="foo bar")
        self.setup_bookmark(url="https://example.com/foo bar")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="note:(foo bar)")
        )
        self.assertCountEqual(list(query), [bm_note])

    def test_field_search_desc_combined_with_tag_and_operator(self):
        """desc:(...) and #tag 在新搜索模式下应返回交集结果"""
        target_tag = self.setup_tag(name="高人")

        matching = self.setup_bookmark(description="观星入门", tags=[target_tag])
        self.setup_bookmark(description="观星入门")
        self.setup_bookmark(tags=[target_tag])

        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(q="desc:(星) and #高人"),
        )
        self.assertCountEqual(list(query), [matching])

    def test_field_search_desc_combined_with_tag_or_operator(self):
        """desc:(...) or #tag 在新搜索模式下应返回并集结果"""
        target_tag = self.setup_tag(name="高人")

        both = self.setup_bookmark(description="观星入门", tags=[target_tag])
        only_desc = self.setup_bookmark(description="观星进阶")
        only_tag = self.setup_bookmark(tags=[target_tag])
        self.setup_bookmark(description="航海")

        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(q="desc:(星) or #高人"),
        )
        self.assertCountEqual(list(query), [both, only_desc, only_tag])

    def test_legacy_search_setting_is_ignored(self):
        """兼容模式停用：配置打开也仍按新版逻辑解析 or 与括号"""
        self.profile.legacy_search = True
        self.profile.save()

        target_tag = self.setup_tag(name="高人")
        both = self.setup_bookmark(description="观星入门", tags=[target_tag])
        only_desc = self.setup_bookmark(description="观星进阶")
        only_tag = self.setup_bookmark(tags=[target_tag])
        self.setup_bookmark(description="航海")

        query = queries.query_bookmarks(
            self.user,
            self.profile,
            BookmarkSearch(q="desc:(星) or #高人"),
        )
        self.assertCountEqual(list(query), [both, only_desc, only_tag])

    def test_field_search_url_with_parentheses(self):
        """url:(...) 使用 url__icontains"""
        bm = self.setup_bookmark(url="https://example.com/path/to/hello")
        self.setup_bookmark(url="https://example.com/other")
        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="url:(/path/to)")
        )
        self.assertCountEqual(list(query), [bm])

    @patch("bookmarks.models.LEGACY_SEARCH_ENABLED", True)
    def test_field_search_domain_strict_match(self):
        """domain:x.com 仅匹配 host 为 x.com，不匹配子域或相似域名 (legacy search mode)"""
        self.profile.legacy_search = True
        self.profile.save()
        bm1 = self.setup_bookmark(url="http://x.com/")
        bm2 = self.setup_bookmark(url="https://x.com:8443/index.html")
        self.setup_bookmark(url="https://sub.x.com/")
        self.setup_bookmark(url="https://v2ex.com/")
        self.setup_bookmark(url="http://x.com.evil.com/")
        self.setup_bookmark(url="https://x.come/")

        query = queries.query_bookmarks(
            self.user, self.profile, BookmarkSearch(q="domain:(x.com)")
        )
        self.assertCountEqual(list(query), [bm1, bm2])
