"""
ChatML 파서 및 프롬프트 변수 치환

ChatML 형식 (<|im_start|>role...content...<|im_end|>)을 OpenAI messages 형식으로 변환하고,
{{text}}, {{instruction}} 등의 변수를 동적으로 치환합니다.
"""

import re
import logging
from typing import List, Dict


logger = logging.getLogger(__name__)


class ChatMLParser:
    """ChatML 형식 파서"""

    # ChatML 역할 패턴: <|im_start|>role\ncontent (다음 <|im_start|> 또는 <|im_end|> 또는 문자열 끝까지)
    ROLE_PATTERN = re.compile(
        r'<\|im_start\|>(\w+)\r?\n(.*?)(?:<\|im_end\|>|(?=<\|im_start\|>|$))',
        re.DOTALL  # . matches newlines
    )

    # 변수 패턴: {{variable_name}}
    VARIABLE_PATTERN = re.compile(r'\{\{(\w+)\}\}')

    @staticmethod
    def is_chatml(template: str) -> bool:
        """
        문자열이 ChatML 형식인지 확인

        Args:
            template: 확인할 템플릿 문자열

        Returns:
            ChatML 형식이면 True

        Example:
            >>> ChatMLParser.is_chatml("<|im_start|>system\\nYou are helpful<|im_end|>")
            True
            >>> ChatMLParser.is_chatml("Regular text")
            False
        """
        return '<|im_start|>' in template

    @staticmethod
    def parse(template: str) -> List[Dict[str, str]]:
        """
        ChatML 템플릿을 OpenAI messages 형식으로 변환

        Args:
            template: ChatML 형식 템플릿

        Returns:
            OpenAI messages 형식의 리스트
            [{"role": "system", "content": "..."},
             {"role": "user", "content": "..."}]

        Raises:
            ValueError: 유효한 ChatML 형식이 아닌 경우

        Example:
            >>> template = '''<|im_start|>system
            ... You are a helpful assistant.
            ... <|im_end|>
            ... <|im_start|>user
            ... Hello!
            ... <|im_end|>'''
            >>> ChatMLParser.parse(template)
            [{'role': 'system', 'content': 'You are a helpful assistant.'},
             {'role': 'user', 'content': 'Hello!'}]
        """
        matches = list(ChatMLParser.ROLE_PATTERN.finditer(template))

        if not matches:
            logger.warning("No valid ChatML blocks found in template")
            raise ValueError("No valid ChatML blocks found in template")

        if len(matches) != template.count("<|im_start|>"):
            raise ValueError("Malformed ChatML message header; expected a role followed by a newline")

        messages = []
        previous_end = 0
        for match in matches:
            # End tags belong to the matched block. Any text between blocks
            # would otherwise be silently discarded, including writing instructions.
            if template[previous_end:match.start()].strip():
                raise ValueError("ChatML text must be inside a message block")
            role, content = match.groups()
            messages.append({
                "role": role.strip(),
                "content": content.strip()
            })
            previous_end = match.end()
        if template[previous_end:].strip():
            raise ValueError("ChatML text must be inside a message block")

        logger.debug(f"Parsed {len(messages)} ChatML messages")
        return messages

    @staticmethod
    def substitute_variables(template: str, variables: Dict[str, str]) -> str:
        """
        템플릿의 변수를 실제 값으로 치환

        Args:
            template: 변수가 포함된 템플릿 문자열
            variables: 변수명-값 딕셔너리

        Returns:
            변수가 치환된 문자열

        Example:
            >>> template = "User said: {{text}}. Instruction: {{instruction}}"
            >>> variables = {"text": "Hello", "instruction": "Translate to French"}
            >>> ChatMLParser.substitute_variables(template, variables)
            'User said: Hello. Instruction: Translate to French'
        """
        # One pass keeps placeholders occurring inside user input literal.
        return ChatMLParser.VARIABLE_PATTERN.sub(
            lambda match: variables.get(match.group(1), match.group(0)), template
        )

    @staticmethod
    def parse_and_substitute(
        template: str,
        variables: Dict[str, str]
    ) -> List[Dict[str, str]]:
        """
        변수 치환 + ChatML 파싱을 한 번에 수행

        Args:
            template: ChatML 형식 템플릿 (변수 포함 가능)
            variables: 변수명-값 딕셔너리

        Returns:
            OpenAI messages 형식의 리스트

        Example:
            >>> template = '''<|im_start|>system
            ... You are a translator.
            ... <|im_end|>
            ... <|im_start|>user
            ... Translate: {{text}}
            ... <|im_end|>'''
            >>> variables = {"text": "Hello world"}
            >>> ChatMLParser.parse_and_substitute(template, variables)
            [{'role': 'system', 'content': 'You are a translator.'},
             {'role': 'user', 'content': 'Translate: Hello world'}]
        """
        # 1. 변수 치환
        # Parse trusted template structure before inserting untrusted text.
        if ChatMLParser.is_chatml(template):
            return [
                {"role": message["role"], "content": ChatMLParser.substitute_variables(
                    message["content"], variables
                )}
                for message in ChatMLParser.parse(template)
            ]
        return [{"role": "user", "content": ChatMLParser.substitute_variables(template, variables)}]

    @staticmethod
    def get_variables_in_template(template: str) -> List[str]:
        """
        템플릿에 포함된 변수 이름 목록 추출

        Args:
            template: 템플릿 문자열

        Returns:
            변수 이름 리스트

        Example:
            >>> template = "{{text}} and {{instruction}} here"
            >>> ChatMLParser.get_variables_in_template(template)
            ['text', 'instruction']
        """
        matches = ChatMLParser.VARIABLE_PATTERN.findall(template)
        return list(dict.fromkeys(matches))  # 중복 제거

