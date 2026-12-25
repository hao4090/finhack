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

    def test_message_points_to_the_other_section(self):
        """报错要指路：密钥若配在另一段，方法下拉框要选对。"""
        from finhack.library.ai import AI
        try:
            AI._require_key({'api_key': ''}, 'chatgpt')
        except ValueError as e:
            msg = str(e)
            assert '[chatgpt]' in msg, msg
            assert '[kimi]' in msg, msg
            assert 'Kimi' in msg, msg
        else:
            raise AssertionError('空密钥应该报错')


class TestMissingSection:
    """段名不对时要直说，而不是后面 KeyError: 'model'。

    【2026-12-25】用户把 [kimi] 段改名成 [MiniMax] → Config.get_config 返回 {}（不抛错），
    后面 `cfgAI['model']` 才炸 KeyError，看着像代码坏了。
    """

    def test_missing_section_raises_clear_error(self, monkeypatch):
        from finhack.library import ai as ai_mod
        monkeypatch.setattr(ai_mod.Config, 'get_config',
                            staticmethod(lambda name, section='default': {}))
        monkeypatch.setattr(ai_mod.Config, 'get_section_list',
                            staticmethod(lambda name: ['chatgpt', 'MiniMax']))
        from finhack.library.ai import AI
        for section in ('kimi', 'chatgpt'):
            try:
                AI._cfg(section)
            except ValueError as e:
                msg = str(e)
                assert '[%s]' % section in msg, msg
                assert 'MiniMax' in msg, msg      # 列出现有段，帮用户对号入座
                assert 'kimi' in msg, msg
            else:
                raise AssertionError('段不存在应该报错：%s' % section)

    def test_existing_section_returned(self, monkeypatch):
        from finhack.library import ai as ai_mod
        monkeypatch.setattr(ai_mod.Config, 'get_config',
                            staticmethod(lambda name, section='default':
                                         {'base_url': 'u', 'api_key': 'k'} if section == 'kimi' else {}))
        from finhack.library.ai import AI
        assert AI._cfg('kimi')['base_url'] == 'u'
