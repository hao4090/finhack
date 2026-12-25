# -*- coding: utf-8 -*-
"""空 LLM 密钥要早点报错，别让 httpx 的 'Illegal header value' 冒充网络故障。

【2026-12-25 实测】ai.conf 的 api_key 为空 → Authorization 头拼成 'Bearer '（尾随空格）
→ httpx 判非法 header → openai SDK 包成 APIConnectionError('Connection error.')，
驾驶舱里显示成「LLM 调用失败(第1批): Connection error.」，看着像网络不通，实际是「没配密钥」。
"""
import os
import sys

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)


class TestRequireKey:
    def test_empty_key_raises_with_clear_message(self):
        from finhack.library.ai import AI
        for cfg in ({'api_key': ''}, {'api_key': '   '}, {'api_key': None}, {}):
            try:
                AI._require_key(cfg, 'chatgpt')
            except ValueError as e:
                msg = str(e)
                assert 'api_key' in msg and 'chatgpt' in msg, msg
            else:
                raise AssertionError('空密钥应该报错，实际没报：%r' % (cfg,))

    def test_non_empty_key_returned_stripped(self):
        from finhack.library.ai import AI
        assert AI._require_key({'api_key': '  sk-abc  '}, 'kimi') == 'sk-abc'

    def test_message_mentions_not_network(self):
        from finhack.library.ai import AI
        try:
            AI._require_key({'api_key': ''}, 'kimi')
        except ValueError as e:
            msg = str(e)
            assert 'Illegal header value' in msg, msg
            assert 'Connection error' in msg, msg
        else:
            raise AssertionError('空密钥应该报错')
