from dataclasses import dataclass
from enum import Enum

from django.utils.translation import gettext_lazy as _

from bookmarks.models import UserProfile
from bookmarks.services.search_syntax import FIELD_NAMES, PRESENCE_NAMES


class TokenType(Enum):
    TERM = "TERM"
    TAG = "TAG"
    SPECIAL_KEYWORD = "SPECIAL_KEYWORD"
    FIELD_TERM = "FIELD_TERM"
    PRESENCE = "PRESENCE"
    AND = "AND"
    OR = "OR"
    NOT = "NOT"
    LPAREN = "LPAREN"
    RPAREN = "RPAREN"
    EOF = "EOF"


@dataclass
class Token:
    type: TokenType
    value: str | tuple[str, str]
    position: int


class SearchQueryTokenizer:
    # 字段名清单定义在 search_syntax 里，前端补全读同一份
    FIELD_NAMES = FIELD_NAMES

    def __init__(self, query: str):
        self.query = query.strip()
        self.position = 0
        self.current_char = self.query[0] if self.query else None

    def advance(self):
        """Move to the next character in the query."""
        self.position += 1
        if self.position >= len(self.query):
            self.current_char = None
        else:
            self.current_char = self.query[self.position]

    def skip_whitespace(self):
        """Skip whitespace characters."""
        while self.current_char and self.current_char.isspace():
            self.advance()

    def peek(self, offset: int = 1) -> str | None:
        index = self.position + offset
        if index >= len(self.query):
            return None
        return self.query[index]

    def read_term(self) -> str:
        """Read a search term."""
        term = ""

        while self.current_char and not self.current_char.isspace():
            if self.current_char == "\\":
                next_char = self.peek()
                if next_char and next_char in "()\"'#!\\":
                    term += next_char
                    self.advance()
                    self.advance()
                    continue
                term += self.current_char
                self.advance()
                continue

            if self.current_char in "()\"'#!":
                break

            term += self.current_char
            self.advance()

        return term

    def read_quoted_string(self, quote_char: str) -> str:
        """Read a quoted string, handling escaped quotes."""
        content = ""
        self.advance()  # skip opening quote

        while self.current_char and self.current_char != quote_char:
            if self.current_char == "\\":
                # Handle escaped characters
                self.advance()
                if self.current_char:
                    if self.current_char == "n":
                        content += "\n"
                    elif self.current_char == "t":
                        content += "\t"
                    elif self.current_char == "r":
                        content += "\r"
                    elif self.current_char == "\\":
                        content += "\\"
                    elif self.current_char == quote_char:
                        content += quote_char
                    else:
                        # For any other escaped character, just include it as-is
                        content += self.current_char
                    self.advance()
            else:
                content += self.current_char
                self.advance()

        if self.current_char == quote_char:
            self.advance()  # skip closing quote
        else:
            # Unclosed quote - we could raise an error here, but let's be lenient
            # and treat it as if the quote was closed at the end
            pass

        return content

    def read_tag(self) -> str:
        """Read a tag (starts with # and continues until whitespace or special chars)."""
        tag = ""
        self.advance()  # skip the # character

        while (
            self.current_char
            and not self.current_char.isspace()
            and self.current_char not in "()\"'"
        ):
            tag += self.current_char
            self.advance()

        return tag

    def read_special_keyword(self) -> str:
        """Read a special keyword (starts with ! and continues until whitespace or special chars)."""
        keyword = ""
        self.advance()  # skip the ! character

        while (
            self.current_char
            and not self.current_char.isspace()
            and self.current_char not in "()\"'"
        ):
            keyword += self.current_char
            self.advance()

        return keyword

    def try_read_presence(self) -> tuple[bool, str] | None:
        """读 `+name` / `-name`：只有已知维度才当条件，否则退回普通词.

        比如 `-1` 这种普通词、以及拼错的维度名，都不该变成「匹配全部」的条件。
        """
        if self.current_char not in "+-":
            return None

        saved_position = self.position
        present = self.current_char == "+"
        self.advance()

        name = ""
        while (
            self.current_char
            and not self.current_char.isspace()
            and self.current_char not in "()\"'"
        ):
            name += self.current_char
            self.advance()

        if name and name.lower() in PRESENCE_NAMES:
            return (present, name.lower())

        self.position = saved_position
        self.current_char = self.query[saved_position]
        return None

    def try_read_field_term(self) -> tuple[str, str] | None:
        """Read field term syntax like field:keyword / field:"phrase" / field:(value)."""
        for field_name in self.FIELD_NAMES:
            prefix = f"{field_name}:"
            if not self.query.startswith(prefix, self.position):
                continue

            # 记住前缀起点：读不到值时要把光标退回去，否则前缀会被静默吃掉
            saved_position = self.position
            self.position += len(prefix)
            self.current_char = (
                self.query[self.position] if self.position < len(self.query) else None
            )

            value = ""
            if self.current_char == "(":
                # 旧写法 field:(...) 继续支持：括号里是一整段字面值，
                # 因此允许空格和转义的括号，不按布尔分组解析
                value = self.read_parenthesized_value(field_name)
            elif self.current_char in ("'", '"'):
                value = self.read_quoted_string(self.current_char)
            elif self.current_char:
                value = self.read_term()

            if value:
                return (field_name, value)

            # 只有前缀、没有值（比如用户刚打完 title: 就回车）：退回去当普通词，
            # 语义与前端 search-query.js 的 tryReadField 保持一致
            self.position = saved_position
            self.current_char = self.query[saved_position]

        return None

    def read_parenthesized_value(self, field_name: str) -> str:
        """读取 field:(...) 中括号内的字面值，支持嵌套括号与 \\( \\) \\\\ 转义."""
        value = ""
        depth = 0

        while self.current_char:
            char = self.current_char

            if char == "\\" and self.peek() in ("(", ")", "\\"):
                value += self.peek()
                self.advance()
                self.advance()
                continue

            if char == "(":
                depth += 1
                self.advance()
                if depth > 1:
                    value += char
                continue

            if char == ")":
                self.advance()
                depth -= 1
                if depth == 0:
                    stripped = value.strip()
                    if not stripped:
                        raise SearchQueryParseError(
                            str(_('Field "%(field)s" has no value') % {"field": field_name}),
                            self.position,
                        )
                    return stripped
                value += char
                continue

            value += char
            self.advance()

        raise SearchQueryParseError(
            str(_('Unclosed "(" in value of field "%(field)s"') % {"field": field_name}),
            self.position,
        )

    def tokenize(self) -> list[Token]:
        """Convert the query string into a list of tokens."""
        tokens = []

        while self.current_char:
            self.skip_whitespace()

            if not self.current_char:
                break

            start_pos = self.position

            if self.current_char == "(":
                tokens.append(Token(TokenType.LPAREN, "(", start_pos))
                self.advance()
            elif self.current_char == ")":
                tokens.append(Token(TokenType.RPAREN, ")", start_pos))
                self.advance()
            elif self.current_char in "\"'":
                # Read a quoted string - always treated as a term
                quote_char = self.current_char
                term = self.read_quoted_string(quote_char)
                if term:
                    tokens.append(Token(TokenType.TERM, term, start_pos))
            elif self.current_char == "#":
                # Read a tag
                tag = self.read_tag()
                # Only add the tag token if it has content
                if tag:
                    tokens.append(Token(TokenType.TAG, tag, start_pos))
            elif self.current_char == "!":
                # Read a special keyword
                keyword = self.read_special_keyword()
                # Only add the keyword token if it has content
                if keyword:
                    tokens.append(Token(TokenType.SPECIAL_KEYWORD, keyword, start_pos))
            else:
                presence = self.try_read_presence()
                if presence is not None:
                    tokens.append(Token(TokenType.PRESENCE, presence, start_pos))
                    continue

                field_term = self.try_read_field_term()
                if field_term is not None:
                    tokens.append(Token(TokenType.FIELD_TERM, field_term, start_pos))
                    continue

                # Read a term and check if it's an operator
                term = self.read_term()
                if not term:
                    # 空词会让下游生成 icontains=""（匹配全部），直接丢弃；
                    # read_term 只在停止字符处返回空串，推进一格避免死循环
                    self.advance()
                    continue

                term_lower = term.lower()

                if term_lower == "and":
                    tokens.append(Token(TokenType.AND, term, start_pos))
                elif term_lower == "or":
                    tokens.append(Token(TokenType.OR, term, start_pos))
                elif term_lower == "not":
                    tokens.append(Token(TokenType.NOT, term, start_pos))
                else:
                    tokens.append(Token(TokenType.TERM, term, start_pos))

        tokens.append(Token(TokenType.EOF, "", len(self.query)))
        return tokens


class SearchExpression:
    pass


@dataclass
class TermExpression(SearchExpression):
    term: str


@dataclass
class TagExpression(SearchExpression):
    tag: str


@dataclass
class SpecialKeywordExpression(SearchExpression):
    keyword: str


@dataclass
class FieldTermExpression(SearchExpression):
    field: str
    term: str


@dataclass
class PresenceExpression(SearchExpression):
    """`+tag` / `-favicon`：某个维度存在或不存在."""

    name: str
    present: bool


@dataclass
class AndExpression(SearchExpression):
    left: SearchExpression
    right: SearchExpression


@dataclass
class OrExpression(SearchExpression):
    left: SearchExpression
    right: SearchExpression


@dataclass
class NotExpression(SearchExpression):
    operand: SearchExpression


class SearchQueryParseError(Exception):
    def __init__(self, message: str, position: int):
        self.message = message
        self.position = position
        super().__init__("%(message)s at position %(position)d" % {"message": message, "position": position})


class SearchQueryParser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.position = 0
        self.current_token = tokens[0] if tokens else Token(TokenType.EOF, "", 0)

    def advance(self):
        """Move to the next token."""
        if self.position < len(self.tokens) - 1:
            self.position += 1
            self.current_token = self.tokens[self.position]

    def consume(self, expected_type: TokenType) -> Token:
        """Consume a token of the expected type or raise an error."""
        if self.current_token.type == expected_type:
            token = self.current_token
            self.advance()
            return token
        else:
            raise SearchQueryParseError(
                str(_("Expected %(expected)s, got %(actual)s") % {"expected": expected_type.value, "actual": self.current_token.type.value}),
                self.current_token.position,
            )

    def parse(self) -> SearchExpression | None:
        """Parse the tokens into an AST."""
        if not self.tokens or (
            len(self.tokens) == 1 and self.tokens[0].type == TokenType.EOF
        ):
            return None

        expr = self.parse_or_expression()

        if self.current_token.type != TokenType.EOF:
            raise SearchQueryParseError(
                str(_("Unexpected token %(token)s") % {"token": self.current_token.type.value}),
                self.current_token.position,
            )

        return expr

    def parse_or_expression(self) -> SearchExpression:
        """Parse OR expressions (lowest precedence)."""
        left = self.parse_and_expression()

        while self.current_token.type == TokenType.OR:
            self.advance()  # consume OR
            right = self.parse_and_expression()
            left = OrExpression(left, right)

        return left

    def parse_and_expression(self) -> SearchExpression:
        """Parse AND expressions (medium precedence), including implicit AND."""
        left = self.parse_not_expression()

        while self.current_token.type == TokenType.AND or self.current_token.type in [
            TokenType.TERM,
            TokenType.TAG,
            TokenType.SPECIAL_KEYWORD,
            TokenType.FIELD_TERM,
            TokenType.PRESENCE,
            TokenType.LPAREN,
            TokenType.NOT,
        ]:
            if self.current_token.type == TokenType.AND:
                self.advance()  # consume explicit AND
            # else: implicit AND (don't advance token)

            right = self.parse_not_expression()
            left = AndExpression(left, right)

        return left

    def parse_not_expression(self) -> SearchExpression:
        """Parse NOT expressions (high precedence)."""
        if self.current_token.type == TokenType.NOT:
            self.advance()  # consume NOT
            operand = self.parse_not_expression()  # right associative
            return NotExpression(operand)

        return self.parse_primary_expression()

    def parse_primary_expression(self) -> SearchExpression:
        """Parse primary expressions (terms, tags, special keywords, and parenthesized expressions)."""
        if self.current_token.type == TokenType.TERM:
            term = self.current_token.value
            self.advance()
            return TermExpression(term)
        elif self.current_token.type == TokenType.TAG:
            tag = self.current_token.value
            self.advance()
            return TagExpression(tag)
        elif self.current_token.type == TokenType.SPECIAL_KEYWORD:
            keyword = self.current_token.value
            self.advance()
            return SpecialKeywordExpression(keyword)
        elif self.current_token.type == TokenType.FIELD_TERM:
            field_name, term = self.current_token.value
            self.advance()
            return FieldTermExpression(field_name, term)
        elif self.current_token.type == TokenType.PRESENCE:
            present, name = self.current_token.value
            self.advance()
            return PresenceExpression(name, present)
        elif self.current_token.type == TokenType.LPAREN:
            self.advance()  # consume (
            expr = self.parse_or_expression()
            self.consume(TokenType.RPAREN)  # consume )
            return expr
        else:
            raise SearchQueryParseError(
                f"Unexpected token {self.current_token.type.value}",
                self.current_token.position,
            )


def parse_search_query(query: str) -> SearchExpression | None:
    if not query or not query.strip():
        return None

    tokenizer = SearchQueryTokenizer(query)
    tokens = tokenizer.tokenize()
    parser = SearchQueryParser(tokens)
    return parser.parse()


def _needs_parentheses(expr: SearchExpression, parent_type: type) -> bool:
    if isinstance(expr, OrExpression) and parent_type == AndExpression:
        return True
    # AndExpression or OrExpression needs parentheses when inside NotExpression
    return bool(
        isinstance(expr, (AndExpression, OrExpression)) and parent_type == NotExpression
    )


def _is_simple_expression(expr: SearchExpression) -> bool:
    """Check if an expression is simple (term, tag, or keyword)."""
    return isinstance(
        expr,
        (
            TermExpression,
            TagExpression,
            SpecialKeywordExpression,
            FieldTermExpression,
            PresenceExpression,
        ),
    )


def _expression_to_string(expr: SearchExpression, parent_type: type = None) -> str:
    if isinstance(expr, TermExpression):
        # Quote terms if they contain spaces or special characters
        if " " in expr.term or any(c in expr.term for c in ["(", ")", '"', "'"]):
            # Escape any quotes in the term
            escaped = expr.term.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'
        return expr.term

    elif isinstance(expr, TagExpression):
        return f"#{expr.tag}"

    elif isinstance(expr, SpecialKeywordExpression):
        return f"!{expr.keyword}"

    elif isinstance(expr, PresenceExpression):
        return f"{'+' if expr.present else '-'}{expr.name}"

    elif isinstance(expr, FieldTermExpression):
        # 需要引号保护的情况：空格、括号、#、! 等会被 tokenizer 断词的字符
        needs_quote = any(c in expr.term for c in " ()#!") or '"' in expr.term
        if needs_quote:
            escaped = expr.term.replace("\\", "\\\\").replace('"', '\\"')
            return f'{expr.field}:"{escaped}"'
        return f"{expr.field}:{expr.term}"

    elif isinstance(expr, NotExpression):
        # Don't pass parent type to children
        operand_str = _expression_to_string(expr.operand, None)
        # Add parentheses if the operand is a binary operation
        if isinstance(expr.operand, (AndExpression, OrExpression)):
            return f"not ({operand_str})"
        return f"not {operand_str}"

    elif isinstance(expr, AndExpression):
        # Don't pass parent type to children - they'll add their own parens only if needed
        left_str = _expression_to_string(expr.left, None)
        right_str = _expression_to_string(expr.right, None)

        # Add parentheses to children if needed for precedence
        if _needs_parentheses(expr.left, AndExpression):
            left_str = f"({left_str})"
        if _needs_parentheses(expr.right, AndExpression):
            right_str = f"({right_str})"

        result = f"{left_str} {right_str}"

        # Add outer parentheses if needed based on parent context
        if parent_type and _needs_parentheses(expr, parent_type):
            result = f"({result})"

        return result

    elif isinstance(expr, OrExpression):
        # Don't pass parent type to children
        left_str = _expression_to_string(expr.left, None)
        right_str = _expression_to_string(expr.right, None)

        # OrExpression children don't need parentheses unless they're also OR (handled by recursion)
        result = f"{left_str} or {right_str}"

        # Add outer parentheses if needed based on parent context
        if parent_type and _needs_parentheses(expr, parent_type):
            result = f"({result})"

        return result

    else:
        raise ValueError(f"Unknown expression type: {type(expr)}")


def expression_to_string(expr: SearchExpression | None) -> str:
    if expr is None:
        return ""
    return _expression_to_string(expr)


def _strip_tag_from_expression(
    expr: SearchExpression | None, tag_name: str, enable_lax_search: bool = False
) -> SearchExpression | None:
    if expr is None:
        return None

    if isinstance(expr, TagExpression):
        # Remove this tag if it matches
        if expr.tag.lower() == tag_name.lower():
            return None
        return expr

    elif isinstance(expr, TermExpression):
        # In lax search mode, also remove terms that match the tag name
        if enable_lax_search and expr.term.lower() == tag_name.lower():
            return None
        return expr

    elif isinstance(expr, SpecialKeywordExpression):
        # Keep special keywords as-is
        return expr

    elif isinstance(expr, (FieldTermExpression, PresenceExpression)):
        return expr

    elif isinstance(expr, NotExpression):
        # Recursively filter the operand
        filtered_operand = _strip_tag_from_expression(
            expr.operand, tag_name, enable_lax_search
        )
        if filtered_operand is None:
            # If the operand is removed, the whole NOT expression should be removed
            return None
        return NotExpression(filtered_operand)

    elif isinstance(expr, AndExpression):
        # Recursively filter both sides
        left = _strip_tag_from_expression(expr.left, tag_name, enable_lax_search)
        right = _strip_tag_from_expression(expr.right, tag_name, enable_lax_search)

        # If both sides are removed, remove the AND expression
        if left is None and right is None:
            return None
        # If one side is removed, return the other side
        elif left is None:
            return right
        elif right is None:
            return left
        else:
            return AndExpression(left, right)

    elif isinstance(expr, OrExpression):
        # Recursively filter both sides
        left = _strip_tag_from_expression(expr.left, tag_name, enable_lax_search)
        right = _strip_tag_from_expression(expr.right, tag_name, enable_lax_search)

        # If both sides are removed, remove the OR expression
        if left is None and right is None:
            return None
        # If one side is removed, return the other side
        elif left is None:
            return right
        elif right is None:
            return left
        else:
            return OrExpression(left, right)

    else:
        # Unknown expression type, return as-is
        return expr


def strip_tag_from_query(
    query: str, tag_name: str, user_profile: UserProfile | None = None
) -> str:
    try:
        ast = parse_search_query(query)
    except SearchQueryParseError:
        return query

    if ast is None:
        return ""

    # Determine if lax search is enabled
    enable_lax_search = False
    if user_profile is not None:
        enable_lax_search = user_profile.tag_search == UserProfile.TAG_SEARCH_LAX

    # Strip the tag from the AST
    filtered_ast = _strip_tag_from_expression(ast, tag_name, enable_lax_search)

    # Convert back to a query string
    return expression_to_string(filtered_ast)


def _extract_tag_names_from_expression(
    expr: SearchExpression | None, enable_lax_search: bool = False
) -> list[str]:
    if expr is None:
        return []

    if isinstance(expr, TagExpression):
        return [expr.tag]

    elif isinstance(expr, TermExpression):
        # In lax search mode, terms are also considered tags
        if enable_lax_search:
            return [expr.term]
        return []

    elif isinstance(expr, SpecialKeywordExpression):
        # Special keywords are not tags
        return []

    elif isinstance(expr, FieldTermExpression):
        # Field terms are not tags
        return []

    elif isinstance(expr, NotExpression):
        # Recursively extract from the operand
        return _extract_tag_names_from_expression(expr.operand, enable_lax_search)

    elif isinstance(expr, (AndExpression, OrExpression)):
        # Recursively extract from both sides and combine
        left_tags = _extract_tag_names_from_expression(expr.left, enable_lax_search)
        right_tags = _extract_tag_names_from_expression(expr.right, enable_lax_search)
        return left_tags + right_tags

    else:
        # Unknown expression type
        return []


def extract_tag_names_from_query(
    query: str, user_profile: UserProfile | None = None
) -> list[str]:
    try:
        ast = parse_search_query(query)
    except SearchQueryParseError:
        return []

    if ast is None:
        return []

    # Determine if lax search is enabled
    enable_lax_search = False
    if user_profile is not None:
        enable_lax_search = user_profile.tag_search == UserProfile.TAG_SEARCH_LAX

    # Extract tag names from the AST
    tag_names = _extract_tag_names_from_expression(ast, enable_lax_search)

    # Deduplicate (case-insensitive) and sort
    seen = set()
    unique_tags = []
    for tag in tag_names:
        tag_lower = tag.lower()
        if tag_lower not in seen:
            seen.add(tag_lower)
            unique_tags.append(tag_lower)

    return sorted(unique_tags)


def _extract_field_terms_from_expression(
    expr: SearchExpression | None, field_name: str
) -> list[str]:
    if expr is None:
        return []

    if isinstance(expr, FieldTermExpression):
        return [expr.term] if expr.field == field_name else []

    elif isinstance(expr, NotExpression):
        return _extract_field_terms_from_expression(expr.operand, field_name)

    elif isinstance(expr, (AndExpression, OrExpression)):
        return _extract_field_terms_from_expression(
            expr.left, field_name
        ) + _extract_field_terms_from_expression(expr.right, field_name)

    else:
        # 普通词、标签、关键词都不属于字段条件
        return []


def _strip_field_terms_from_expression(
    expr: SearchExpression | None, field_name: str
) -> SearchExpression | None:
    """摘掉某个字段的全部条件，其余结构保持不变（用于点字段芯片时替换而不是叠加）."""
    if expr is None:
        return None

    if isinstance(expr, FieldTermExpression):
        return None if expr.field == field_name else expr

    elif isinstance(expr, (TermExpression, TagExpression, SpecialKeywordExpression)):
        return expr

    elif isinstance(expr, NotExpression):
        filtered_operand = _strip_field_terms_from_expression(expr.operand, field_name)
        if filtered_operand is None:
            return None
        return NotExpression(filtered_operand)

    elif isinstance(expr, AndExpression):
        left = _strip_field_terms_from_expression(expr.left, field_name)
        right = _strip_field_terms_from_expression(expr.right, field_name)
        if left is None and right is None:
            return None
        if left is None:
            return right
        if right is None:
            return left
        return AndExpression(left, right)

    elif isinstance(expr, OrExpression):
        left = _strip_field_terms_from_expression(expr.left, field_name)
        right = _strip_field_terms_from_expression(expr.right, field_name)
        if left is None and right is None:
            return None
        if left is None:
            return right
        if right is None:
            return left
        return OrExpression(left, right)

    else:
        return expr


def format_field_value(field_name: str, value: str) -> str:
    """按 tokenizer 的断词规则写一个字段条件：会被断词的字符用引号包住并转义."""
    if not value:
        return ""
    if any(char in value for char in ' ()#!"'):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'{field_name}:"{escaped}"'
    return f"{field_name}:{value}"


def replace_field_terms_in_query(
    query: str, field_name: str, values: list[str]
) -> str:
    """把 query 里某个字段的条件整体替换成 values。

    重组走 AST，因此 `a or b` 这类查询不会被简单的文字拼接改掉语义：
    新条件与整棵表达式做 AND，必要时把原表达式加括号。
    """
    new_terms = [format_field_value(field_name, value) for value in values if value]

    try:
        ast = parse_search_query(query)
    except SearchQueryParseError:
        # 查询本身非法：不动用户的原文，只把新条件接到末尾
        return " ".join(part for part in [query.strip(), *new_terms] if part)

    stripped = _strip_field_terms_from_expression(ast, field_name) if ast else None

    parts = []
    if stripped is not None:
        text = expression_to_string(stripped)
        if isinstance(stripped, OrExpression):
            text = f"({text})"
        parts.append(text)
    parts.extend(new_terms)

    return " ".join(part for part in parts if part)


def extract_field_terms_from_query(query: str, field_name: str) -> list[str]:
    """收集查询里某个字段的全部值，供侧边栏判断选中态、域名/作者芯片复用。

    只看字段值、不关心布尔结构，查询解析失败时返回空列表——这是展示用途，
    非法查询的错误提示由视图层统一负责。
    """
    try:
        ast = parse_search_query(query)
    except SearchQueryParseError:
        return []

    return _extract_field_terms_from_expression(ast, field_name)

