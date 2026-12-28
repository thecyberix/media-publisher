from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from catalog_parser.translation.index import (
    Bm25Index,
    CorpusDoc,
    build_index,
    build_metadata_index,
    load_corpus_pairs,
    load_metadata_corpus_pairs,
    save_index,
    tokenize,
)
from catalog_parser.translation.rag_translate import (
    ChatConfig,
    OpenAIChatConfig,
    apply_translation_casing,
    build_batch_messages,
    build_metadata_messages,
    build_single_cue_messages,
    chat_completion,
    chat_config_from_env,
    parse_batch_translations,
    requires_all_caps,
    token_jaccard,
    translate_cue_texts,
    translate_metadata_field,
)


class Bm25IndexTests(unittest.TestCase):
    def test_tokenize_lowercases_and_splits(self) -> None:
        self.assertEqual(tokenize("Hello, World!"), ["hello", "world"])

    def test_retrieve_prefers_lexical_match(self) -> None:
        docs = [
            CorpusDoc(en="Be the boss of your life", bg="Бъдете господар", video_title="A"),
            CorpusDoc(en="How many hours he sleeps", bg="Колко часа спи", video_title="B"),
            CorpusDoc(en="Celebrate guru purnima", bg="Празнувайте", video_title="C"),
        ]
        index = Bm25Index(docs)
        hits = index.retrieve("boss of your life", k=2)
        self.assertEqual(len(hits), 1)
        self.assertIn("boss", hits[0].en.lower())
        self.assertEqual(hits[0].bg, "Бъдете господар")

        sleep_hits = index.retrieve("hours he sleeps", k=1)
        self.assertEqual(sleep_hits[0].bg, "Колко часа спи")

    def test_build_excludes_holdout_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pairs = root / "pairs.jsonl"
            holdout = root / "holdout.json"
            index_path = root / "bm25_index.json"
            pairs.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "video_title": "Keep Me",
                                "en": "inner engineering works",
                                "bg": "вътрешното инженерство работи",
                            }
                        ),
                        json.dumps(
                            {
                                "video_title": "Hold Me Out",
                                "en": "holdout only phrase",
                                "bg": "само холдаут",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            holdout.write_text(
                json.dumps(
                    {
                        "videos": [{"title": "Hold Me Out"}],
                    }
                ),
                encoding="utf-8",
            )
            docs = load_corpus_pairs(pairs, holdout_path=holdout, exclude_holdout=True)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0].video_title, "Keep Me")

            index = build_index(pairs, holdout_path=holdout)
            save_index(index, index_path)
            loaded = Bm25Index.from_dict(
                json.loads(index_path.read_text(encoding="utf-8"))
            )
            hits = loaded.retrieve("inner engineering", k=1)
            self.assertEqual(hits[0].bg, "вътрешното инженерство работи")
            miss = loaded.retrieve("holdout only phrase", k=1)
            self.assertEqual(miss, [])

    def test_metadata_pairs_filter_by_kind_and_holdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pairs = root / "metadata_pairs.jsonl"
            holdout = root / "holdout.json"
            pairs.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "kind": "title",
                                "video_title": "Keep Title",
                                "en": "Be the boss of your life",
                                "bg": "Бъдете господар на живота си",
                            }
                        ),
                        json.dumps(
                            {
                                "kind": "description",
                                "video_title": "Keep Title",
                                "en": "A short description about joy.",
                                "bg": "Кратко описание за радостта.",
                            }
                        ),
                        json.dumps(
                            {
                                "kind": "title",
                                "video_title": "Hold Me Out",
                                "en": "holdout title phrase",
                                "bg": "холдаут заглавие",
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            holdout.write_text(
                json.dumps({"videos": [{"title": "Hold Me Out"}]}),
                encoding="utf-8",
            )
            titles = load_metadata_corpus_pairs(
                pairs, kind="title", holdout_path=holdout, exclude_holdout=True
            )
            descs = load_metadata_corpus_pairs(
                pairs, kind="description", holdout_path=holdout, exclude_holdout=True
            )
            self.assertEqual(len(titles), 1)
            self.assertEqual(titles[0].en, "Be the boss of your life")
            self.assertEqual(len(descs), 1)
            self.assertIn("joy", descs[0].en)

            index = build_metadata_index(pairs, kind="title", holdout_path=holdout)
            hits = index.retrieve("boss of your life", k=1)
            self.assertEqual(hits[0].bg, "Бъдете господар на живота си")


class RagTranslateTests(unittest.TestCase):
    def test_requires_all_caps_for_reel_and_short(self) -> None:
        self.assertTrue(requires_all_caps("Reel"))
        self.assertTrue(requires_all_caps("short"))
        self.assertFalse(requires_all_caps("Video"))
        self.assertFalse(requires_all_caps(None))
        self.assertFalse(requires_all_caps(""))

    def test_apply_translation_casing(self) -> None:
        text = "Вижте, само ако шефът е компетентен."
        self.assertEqual(
            apply_translation_casing(text, "Reel"),
            "ВИЖТЕ, САМО АКО ШЕФЪТ Е КОМПЕТЕНТЕН.",
        )
        self.assertEqual(
            apply_translation_casing(text, "Short"),
            "ВИЖТЕ, САМО АКО ШЕФЪТ Е КОМПЕТЕНТЕН.",
        )
        self.assertEqual(apply_translation_casing(text, "Video"), text)
        self.assertEqual(apply_translation_casing(text, None), text)

    def test_prompt_packing_includes_examples(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        examples = [
            CorpusHit(en="Be joyful", bg="Бъдете радостни", video_title="X", score=1.0)
        ]
        messages = build_single_cue_messages("Be silent", examples)
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Be joyful", messages[1]["content"])
        self.assertIn("Бъдете радостни", messages[1]["content"])
        self.assertIn("Be silent", messages[1]["content"])
        self.assertNotIn("ALL CAPS", messages[1]["content"])

        reel_messages = build_single_cue_messages(
            "Be silent",
            examples,
            record_type="Reel",
        )
        self.assertIn("ALL CAPS", reel_messages[1]["content"])

        video_messages = build_single_cue_messages(
            "Be silent",
            examples,
            record_type="Video",
        )
        self.assertIn("normal sentence capitalization", video_messages[1]["content"])

        batch = build_batch_messages(["One", "Two"], [examples, examples], record_type="Short")
        self.assertIn("Cue 1", batch[1]["content"])
        self.assertIn("Cue 2", batch[1]["content"])
        self.assertIn("JSON array", batch[1]["content"])
        self.assertIn("ALL CAPS", batch[1]["content"])
        self.assertIn("English to translate", batch[1]["content"])
        self.assertIn("line break", batch[1]["content"])
        self.assertIn("Previous subtitle", batch[1]["content"])

    def test_parse_batch_translations(self) -> None:
        self.assertEqual(
            parse_batch_translations('["А", "Б"]', 2),
            ["А", "Б"],
        )
        self.assertEqual(
            parse_batch_translations("```json\n[\"А\", \"Б\"]\n```", 2),
            ["А", "Б"],
        )

    def test_parse_caption_lines_keeps_only_caption(self) -> None:
        from catalog_parser.translation.rag_translate import (
            CAPTION_EXTRACT_PROMPT,
            parse_caption_lines_json,
            CANVA_COVER_EXTRACT_PROMPT,
        )

        self.assertIn("Do not return every string on the image.", CAPTION_EXTRACT_PROMPT)
        self.assertIn('"ignored"', CAPTION_EXTRACT_PROMPT)
        self.assertNotIn("Do not return every string on the image.", CANVA_COVER_EXTRACT_PROMPT)
        self.assertIn("every designed English text overlay", CANVA_COVER_EXTRACT_PROMPT)
        self.assertIn("Wisdom Bomb", CAPTION_EXTRACT_PROMPT)
        self.assertIn("Wisdom Bomb", CANVA_COVER_EXTRACT_PROMPT)
        self.assertIn("standalone Sadhguru signature", CAPTION_EXTRACT_PROMPT)
        self.assertIn("standalone Sadhguru signature", CANVA_COVER_EXTRACT_PROMPT)
        self.assertIn("Do not join stacked rows into one line", CAPTION_EXTRACT_PROMPT)
        self.assertIn("Do not join stacked rows into one line", CANVA_COVER_EXTRACT_PROMPT)
        self.assertNotIn("keep those lines together", CAPTION_EXTRACT_PROMPT)
        from catalog_parser.translation.rag_translate import (
            build_metadata_messages,
            metadata_caption_system_prompt,
        )

        caption_prompt = metadata_caption_system_prompt()
        self.assertIn("Do not add words or lines", caption_prompt)
        self.assertIn("Изживейте", caption_prompt)
        self.assertIn("Ферментирали", caption_prompt)
        self.assertIn("ALL CAPITALS", caption_prompt)
        self.assertIn("line arrangement", caption_prompt)
        self.assertIn("including a short function word that starts the line", caption_prompt)
        self.assertNotIn("unless they start the line", caption_prompt)
        self.assertNotIn("one-word English line", caption_prompt)
        self.assertNotIn("same number of lines and line breaks", caption_prompt)
        messages = build_metadata_messages(
            "Experience\nLiving\nMukti",
            [],
            kind="caption",
        )
        self.assertIn("Изживейте", messages[1]["content"])
        self.assertIn("ALL CAPITALS", messages[1]["content"])
        self.assertIn("line arrangement", messages[1]["content"])
        self.assertNotIn("exact number of lines", messages[1]["content"])
        self.assertIn("proper name inside the headline", CAPTION_EXTRACT_PROMPT)
        self.assertIn("entirely in capital letters", CAPTION_EXTRACT_PROMPT)
        self.assertIn("entirely in capital letters", CANVA_COVER_EXTRACT_PROMPT)
        self.assertNotIn("speaker or guest names", CAPTION_EXTRACT_PROMPT)
        self.assertEqual(
            parse_caption_lines_json(
                '{"caption": ["Life on the Edge"], "ignored": ["Sadhguru", "2024"]}'
            ),
            ["Life on the Edge"],
        )
        self.assertEqual(
            parse_caption_lines_json('{"caption": [], "ignored": ["SAVE SOIL"]}'),
            [],
        )
        self.assertEqual(
            parse_caption_lines_json(
                '{"caption": ["Soak in", "ENLIGHTENMENT"], "ignored": ["with Sadhguru"]}'
            ),
            ["Soak in", "ENLIGHTENMENT"],
        )
        self.assertEqual(
            parse_caption_lines_json(
                '{"caption": ["Why Chilled", "Water"], "ignored": ["IS NOT GOOD FOR YOU"]}',
                include_ignored=True,
            ),
            ["Why Chilled", "Water", "IS NOT GOOD FOR YOU"],
        )

    def test_side_series_label_is_not_caption(self) -> None:
        from catalog_parser.translation.rag_translate import (
            extract_caption_lines_from_image,
            is_side_series_line,
            without_side_series_lines,
        )

        self.assertTrue(is_side_series_line("Wisdom Bomb"))
        self.assertTrue(is_side_series_line("Wisdom Bomb ....."))
        self.assertTrue(is_side_series_line("Wisdom Bomb 09"))
        self.assertTrue(is_side_series_line("09"))
        self.assertTrue(is_side_series_line("12"))
        self.assertFalse(is_side_series_line("Is Life Hard?"))
        self.assertEqual(
            without_side_series_lines(
                [
                    "Wisdom Bomb",
                    "09",
                    "Increase Your",
                    "Productivity",
                ]
            ),
            ["Increase Your", "Productivity"],
        )
        raw = (
            '{"caption": ["Wisdom Bomb", "12", "A Simple Way", "to Beat", '
            '"Compulsions"], "ignored": ["Wisdom Bomb", "11"]}'
        )
        with patch(
            "catalog_parser.translation.rag_translate.chat_completion_with_image",
            return_value=raw,
        ):
            lines = extract_caption_lines_from_image(
                b"jpeg",
                ChatConfig(api_key="test", provider="openai"),
                include_all_overlay=True,
            )
        self.assertEqual(lines, ["A Simple Way", "to Beat", "Compulsions"])

    def test_signature_line_is_not_translated(self) -> None:
        from catalog_parser.translation.rag_translate import (
            extract_caption_lines_from_image,
            is_signature_line,
            without_signature_lines,
        )

        self.assertTrue(is_signature_line("Sadhguru"))
        self.assertTrue(is_signature_line("Sadhguru."))
        self.assertTrue(is_signature_line("- Sadhguru"))
        self.assertTrue(is_signature_line("SADHGURU"))
        self.assertFalse(is_signature_line("Sadhguru?"))
        self.assertFalse(is_signature_line("with Sadhguru"))
        self.assertFalse(is_signature_line("Shiva"))
        self.assertEqual(
            without_signature_lines(
                ["Shiva", "A Compulsive", "Lover", "Sadhguru"]
            ),
            ["Shiva", "A Compulsive", "Lover"],
        )
        raw = (
            '{"caption": ["Shiva", "A Compulsive", "Lover", "Sadhguru"], '
            '"ignored": []}'
        )
        with patch(
            "catalog_parser.translation.rag_translate.chat_completion_with_image",
            return_value=raw,
        ):
            lines = extract_caption_lines_from_image(
                b"jpeg",
                ChatConfig(api_key="test", provider="openai"),
                include_all_overlay=True,
            )
        self.assertEqual(lines, ["Shiva", "A Compulsive", "Lover"])

    def test_match_source_newlines_and_quote_repair(self) -> None:
        from catalog_parser.translation.rag_translate import (
            match_source_newlines,
            polish_subtitle_translations,
            repair_bulgarian_quotes,
        )

        self.assertEqual(
            match_source_newlines("I SAID, MA'AM", "КАЗАХ:\n\nГОСПОЖО"),
            "КАЗАХ: ГОСПОЖО",
        )
        self.assertEqual(
            match_source_newlines("LINE ONE\nLINE TWO", "РЕД ЕДИН\n\nРЕД ДВА"),
            "РЕД ЕДИН\nРЕД ДВА",
        )
        # Model breaks stay, including when English word counts differ.
        self.assertEqual(
            match_source_newlines(
                "HOW TO LIVE\nA JOYFUL LIFE",
                "КАК ДА ЖИВЕЕМ\nРадостен Живот",
            ),
            "КАК ДА ЖИВЕЕМ\nРадостен Живот",
        )
        self.assertEqual(
            match_source_newlines(
                "Living Fully\nVS HOLDING BACK",
                "Да живееш пълноценно\nсрещу сдържането",
            ),
            "Да живееш пълноценно\nсрещу сдържането",
        )
        self.assertEqual(
            match_source_newlines(
                "Living Fully\nVS HOLDING BACK",
                "Да живееш пълноценно срещу сдържането",
            ),
            "Да живееш пълноценно срещу сдържането",
        )
        self.assertEqual(
            match_source_newlines(
                "Best & Worst\nFermented\nFoods",
                "Най-добрите и Най-лошите\nФерментирали Храни",
            ),
            "Най-добрите и Най-лошите\nФерментирали\nХрани",
        )
        self.assertEqual(
            match_source_newlines(
                "Best & Worst\nFermented\nFoods",
                "Най-добрите и Най-лошите Ферментирали Храни",
            ),
            "Най-добрите и Най-лошите\nФерментирали\nХрани",
        )
        self.assertEqual(
            match_source_newlines(
                "Experience\nLiving\nMukti",
                "Изживейте\nМукти",
            ),
            "Изживейте\nМукти",
        )
        self.assertEqual(
            match_source_newlines(
                "Hello\nNamaskar\nWhat do you choose?",
                "Здравей Намаскар Какво избирате?",
            ),
            "Здравей Намаскар Какво избирате?",
        )
        self.assertEqual(
            match_source_newlines(
                "Soak in\nEcstasy of\nENLIGHTENMENT\nwith Sadhguru",
                "Потопете се в\nекстаза на\nПРОСВЕТЛЕНИЕТО",
            ),
            "Потопете се в\nекстаза на\nПРОСВЕТЛЕНИЕТО",
        )

        from catalog_parser.translation.rag_translate import parse_caption_lines_json

        self.assertEqual(
            parse_caption_lines_json('["Line one", "Line two"]'),
            ["Line one", "Line two"],
        )
        self.assertEqual(parse_caption_lines_json("[]"), [])

        sources = [
            'I said, "ma\'am, i am well!',
            'How are you?"',
        ]
        translations = [
            "КАЗАХ: „ГОСПОЖО, АЗ\nДОБРЕ СЪМ!",
            "КАК СИ?",
        ]
        polished = polish_subtitle_translations(sources, translations)
        self.assertEqual(polished[0], "КАЗАХ: „ГОСПОЖО, АЗ ДОБРЕ СЪМ!")
        self.assertEqual(polished[1], "КАК СИ?“")

        paired = repair_bulgarian_quotes(
            ['She asked, "How are you?"'],
            ["Тя попита: КАК СИ?"],
        )
        self.assertIn("„", paired[0])
        self.assertIn("“", paired[0])

        from catalog_parser.translation.rag_translate import (
            normalize_bg_quote_punctuation,
        )

        self.assertEqual(
            normalize_bg_quote_punctuation("ПОПИТА: „КАК СТЕ“?"),
            "ПОПИТА: „КАК СТЕ?“",
        )

    def test_parse_batch_translations_repairs_bulgarian_dialogue_quotes(self) -> None:
        samples = [
            (
                '["МОЖЕ БИ ТЯ Е НАД 75.", "ТЯ ДОЙДЕ ПРИ МЕН С УСМИВКА И", '
                '"МИЛО И ПРОСТО МЕ ПОПИТА:", "„КАК СИ?"", "КАЗАХ: „ГОСПОЖО, АЗ"]',
                [
                    "МОЖЕ БИ ТЯ Е НАД 75.",
                    "ТЯ ДОЙДЕ ПРИ МЕН С УСМИВКА И",
                    "МИЛО И ПРОСТО МЕ ПОПИТА:",
                    "„КАК СИ?",
                    "КАЗАХ: „ГОСПОЖО, АЗ",
                ],
            ),
            (
                '[\n  "НЕ ВИ КАЗВАМ,",\n  "„ЯЖТЕ МНОГО СЛАДКО."",\n  '
                '"ВСИЧКО, КОЕТО ВИ КАЗВАМ, Е",\n  "НЕ СЕ БОРЕТЕ С НЕГО.",\n  '
                '"АКО СЕ СЪСРЕДОТОЧИТЕ ВЪРХУ ТОВА КАК"\n]',
                [
                    "НЕ ВИ КАЗВАМ,",
                    "„ЯЖТЕ МНОГО СЛАДКО.",
                    "ВСИЧКО, КОЕТО ВИ КАЗВАМ, Е",
                    "НЕ СЕ БОРЕТЕ С НЕГО.",
                    "АКО СЕ СЪСРЕДОТОЧИТЕ ВЪРХУ ТОВА КАК",
                ],
            ),
            (
                '["ГРЕШНО В ЖИВОТА ВИ,", "ПЪРВОТО НЕЩО Е ДА ВИДИТЕ,", '
                '"„МОЖЕ БИ АЗ СЪМ ПРИЧИНАТА ЗА ТОВА."", "ПОГЛЕДНЕТЕ ВНИМАТЕЛНО.", '
                '"АКО НЕ СТЕ ВИЕ,"]',
                [
                    "ГРЕШНО В ЖИВОТА ВИ,",
                    "ПЪРВОТО НЕЩО Е ДА ВИДИТЕ,",
                    "„МОЖЕ БИ АЗ СЪМ ПРИЧИНАТА ЗА ТОВА.",
                    "ПОГЛЕДНЕТЕ ВНИМАТЕЛНО.",
                    "АКО НЕ СТЕ ВИЕ,",
                ],
            ),
            (
                '["„ТОВА Е ЛУД ЧОВЕК."", "ЗАЩОТО", "ЗА ПОВЕЧЕТО ХОРА,", '
                '"УМЪТ ИМ НЕ МОЖЕ ДА ОСТАНЕ", "НА КАКВОТО И ДА Е ЕДНО НЕЩО"]',
                [
                    "„ТОВА Е ЛУД ЧОВЕК.",
                    "ЗАЩОТО",
                    "ЗА ПОВЕЧЕТО ХОРА,",
                    "УМЪТ ИМ НЕ МОЖЕ ДА ОСТАНЕ",
                    "НА КАКВОТО И ДА Е ЕДНО НЕЩО",
                ],
            ),
        ]
        for raw, expected in samples:
            with self.subTest(raw=raw[:40]):
                self.assertEqual(parse_batch_translations(raw, 5), expected)

    def test_translate_cue_texts_retries_singles_when_batch_json_broken(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return [
                    CorpusHit(
                        en="similar " + query_en,
                        bg="подобно",
                        video_title="T",
                        score=1.0,
                    )
                ]

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        broken = MagicMock()
        broken.status_code = 200
        broken.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '["not", "valid", json]',
                    }
                }
            ]
        }
        single_a = MagicMock()
        single_a.status_code = 200
        single_a.json.return_value = {
            "choices": [{"message": {"content": "Първо"}}]
        }
        single_b = MagicMock()
        single_b.status_code = 200
        single_b.json.return_value = {
            "choices": [{"message": {"content": "Второ"}}]
        }
        fake_session = MagicMock()
        fake_session.post.side_effect = [broken, single_a, single_b]

        out = translate_cue_texts(
            ["First", "Second"],
            FakeIndex(),
            config,
            top_k=2,
            batch_size=5,
            session=fake_session,
        )
        self.assertEqual(out, ["Първо", "Второ"])
        self.assertEqual(fake_session.post.call_count, 3)

    def test_token_jaccard(self) -> None:
        self.assertEqual(token_jaccard("а б в", "а б в"), 1.0)
        self.assertGreater(token_jaccard("а б в", "а б г"), 0.4)
        self.assertEqual(token_jaccard("а", "б"), 0.0)

    def test_translate_cue_texts_mocks_http(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return [
                    CorpusHit(
                        en="similar " + query_en,
                        bg="подобно",
                        video_title="T",
                        score=1.0,
                    )
                ]

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [{"message": {"content": '["Първо", "Второ"]'}}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_cue_texts(
            ["First", "Second"],
            FakeIndex(),
            config,
            top_k=2,
            batch_size=5,
            session=fake_session,
        )
        self.assertEqual(out, ["Първо", "Второ"])
        fake_session.post.assert_called_once()
        kwargs = fake_session.post.call_args.kwargs
        self.assertIn("Authorization", kwargs["headers"])
        self.assertEqual(kwargs["json"]["model"], "gpt-4o-mini")

    def test_translate_cue_texts_uppercases_reel(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return [
                    CorpusHit(
                        en="similar",
                        bg="подобно",
                        video_title="T",
                        score=1.0,
                    )
                ]

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [{"message": {"content": '["Първо", "Второ"]'}}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_cue_texts(
            ["First", "Second"],
            FakeIndex(),
            config,
            top_k=2,
            batch_size=5,
            record_type="Reel",
            session=fake_session,
        )
        self.assertEqual(out, ["ПЪРВО", "ВТОРО"])
        prompt = fake_session.post.call_args.kwargs["json"]["messages"][1]["content"]
        self.assertIn("ALL CAPS", prompt)

    def test_anthropic_chat_completion_mocks_http(self) -> None:
        config = ChatConfig(
            api_key="ant-key",
            provider="anthropic",
            model="claude-sonnet-4-6",
        )
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "content": [{"type": "text", "text": "Здравей"}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        text = chat_completion(
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ],
            config,
            session=fake_session,
        )
        self.assertEqual(text, "Здравей")
        kwargs = fake_session.post.call_args.kwargs
        self.assertEqual(kwargs["headers"]["x-api-key"], "ant-key")
        self.assertIn("anthropic-version", kwargs["headers"])
        self.assertEqual(kwargs["json"]["model"], "claude-sonnet-4-6")
        self.assertEqual(kwargs["json"]["temperature"], 0.2)
        self.assertEqual(kwargs["json"]["system"], "sys")
        self.assertEqual(kwargs["json"]["messages"][0]["role"], "user")
        self.assertTrue(str(fake_session.post.call_args.args[0]).endswith("/v1/messages"))

    def test_sonnet_5_6_omits_temperature(self) -> None:
        config = ChatConfig(
            api_key="ant-key",
            provider="anthropic",
            model="claude-sonnet-5-6",
        )
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "content": [{"type": "text", "text": "Цитат"}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        chat_completion(
            [{"role": "user", "content": "quote"}],
            config,
            session=fake_session,
        )
        body = fake_session.post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "claude-sonnet-5-6")
        self.assertNotIn("temperature", body)
        self.assertNotIn("top_p", body)
        self.assertNotIn("top_k", body)

    def test_chat_config_none_provider_raises(self) -> None:
        env = {
            "TRANSLATION_JSON": '{"provider": "none"}',
            "TRANSLATION_API_KEY": "shared-key",
            "ANTHROPIC_API_KEY": "ant-key",
        }
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(RuntimeError, "disables AI translation"):
                chat_config_from_env()

    def test_chat_config_uses_shared_translation_env(self) -> None:
        env = {
            "TRANSLATION_API_KEY": "shared-key",
            "TRANSLATION_JSON": (
                '{"provider": "anthropic", '
                '"default": {"model": "claude-sonnet-4-6", "max_tokens": 1234}}'
            ),
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
        }
        with patch.dict(os.environ, env, clear=False):
            config = chat_config_from_env()
        self.assertEqual(config.provider, "anthropic")
        self.assertEqual(config.api_key, "shared-key")
        self.assertEqual(config.model, "claude-sonnet-4-6")
        self.assertEqual(config.max_tokens, 1234)
        self.assertEqual(config.caption_model, "claude-sonnet-5-6")
        self.assertEqual(config.caption_max_tokens, 4096)
        self.assertEqual(config.base_url, "https://api.anthropic.com")

    def test_chat_config_openai_uses_official_host(self) -> None:
        env = {
            "TRANSLATION_JSON": '{"provider": "openai"}',
            "TRANSLATION_API_KEY": "sk-test",
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
            "OPENAI_MODEL": "",
        }
        with patch.dict(os.environ, env, clear=False):
            config = chat_config_from_env()
        self.assertEqual(config.provider, "openai")
        self.assertEqual(config.model, "gpt-4o-mini")
        self.assertEqual(config.base_url, "https://api.openai.com/v1")

    def test_chat_config_ignores_translation_base_url(self) -> None:
        env = {
            "TRANSLATION_JSON": '{"provider": "anthropic"}',
            "TRANSLATION_API_KEY": "shared-key",
            "TRANSLATION_BASE_URL": "https://proxy.example/v1",
            "ANTHROPIC_MODEL": "",
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
        }
        with patch.dict(os.environ, env, clear=False):
            config = chat_config_from_env()
        self.assertEqual(config.base_url, "https://api.anthropic.com")
        self.assertEqual(config.model, "claude-sonnet-5-5")
        self.assertEqual(config.max_tokens, 4096)
        self.assertEqual(config.caption_model, "claude-sonnet-5-6")
        self.assertEqual(config.caption_max_tokens, 4096)

    def test_chat_config_reads_caption_model_and_caps_from_json(self) -> None:
        env = {
            "TRANSLATION_API_KEY": "shared-key",
            "TRANSLATION_JSON": (
                '{"provider": "anthropic", '
                '"default": {"model": "claude-sonnet-5-5", "max_tokens": 2048}, '
                '"caption": {"model": "claude-sonnet-5-6", "max_tokens": 1024}}'
            ),
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
        }
        with patch.dict(os.environ, env, clear=False):
            config = chat_config_from_env()
        self.assertEqual(config.model, "claude-sonnet-5-5")
        self.assertEqual(config.max_tokens, 2048)
        self.assertEqual(config.caption_model, "claude-sonnet-5-6")
        self.assertEqual(config.caption_max_tokens, 1024)

    def test_chat_config_rejects_invalid_translation_json(self) -> None:
        env = {
            "TRANSLATION_API_KEY": "shared-key",
            "TRANSLATION_JSON": "claude-sonnet-5-5",
        }
        with patch.dict(os.environ, env, clear=False):
            with self.assertRaisesRegex(RuntimeError, "TRANSLATION_JSON must be JSON"):
                chat_config_from_env()

    def test_chat_config_uses_anthropic_key_when_json_selects_anthropic(self) -> None:
        env = {
            "TRANSLATION_JSON": '{"provider": "anthropic"}',
            "ANTHROPIC_API_KEY": "ant-test",
            "OPENAI_API_KEY": "openai-test",
            "ANTHROPIC_MODEL": "claude-sonnet-4-6",
            "TRANSLATION_API_KEY": "",
        }
        with patch.dict(os.environ, env, clear=False):
            config = chat_config_from_env()
        self.assertEqual(config.provider, "anthropic")
        self.assertEqual(config.api_key, "ant-test")
        self.assertEqual(config.model, "claude-sonnet-4-6")

    def test_translate_metadata_field_mocks_http(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return [
                    CorpusHit(
                        en="Be joyful",
                        bg="Бъдете радостни",
                        video_title="T",
                        score=1.0,
                    )
                ]

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [{"message": {"content": "Бъдете спокойни"}}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_metadata_field(
            "Be calm",
            kind="title",
            index=FakeIndex(),
            config=config,
            top_k=2,
            session=fake_session,
        )
        self.assertEqual(out, "Бъдете спокойни")
        messages = fake_session.post.call_args.kwargs["json"]["messages"]
        self.assertIn("YouTube title", messages[1]["content"])
        self.assertIn("Be joyful", messages[1]["content"])
        self.assertIn("Be calm", messages[1]["content"])

        title_messages = build_metadata_messages(
            "Hello",
            [
                CorpusHit(
                    en="Hi", bg="Здравей", video_title="X", score=1.0
                )
            ],
            kind="title",
        )
        self.assertIn("title", title_messages[1]["content"].lower())
        desc_messages = build_metadata_messages(
            "A longer description.",
            [],
            kind="description",
        )
        self.assertIn("paragraph", desc_messages[1]["content"].lower())
        caption_messages = build_metadata_messages(
            "BE JOYFUL\nALWAYS",
            [],
            kind="caption",
        )
        self.assertIn("caption", caption_messages[1]["content"].lower())
        self.assertIn("no notes and no second version", caption_messages[1]["content"])
        self.assertIn("line arrangement", caption_messages[1]["content"])
        self.assertIn("ALL CAPITALS", caption_messages[1]["content"])
        self.assertIn("named person", caption_messages[1]["content"])
        self.assertIn("Keep proper names.", caption_messages[0]["content"])
        self.assertIn("ALL CAPITALS", caption_messages[0]["content"])

    def test_caption_translation_keeps_model_formatting(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return []

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        model_text = "Може ли Сексът\nда бъде използван\nЗа Издигане на\nСъзнанието?"
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [{"message": {"content": model_text}}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_metadata_field(
            "Can Sex\nbe Used\nto Raise\nConsciousness?",
            kind="caption",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        self.assertEqual(out, model_text)

    def test_caption_translation_drops_an_unlabeled_note_and_keeps_the_revision(self) -> None:
        from catalog_parser.translation.index import CorpusHit
        from catalog_parser.translation.rag_translate import strip_translator_notes

        noted = (
            "Крайният\nоргазъм\n\n"
            "Hmm, the English has three rows: \"The\" / \"Ultimate\" / \"Orgasm\". "
            "Bulgarian has no separate article, so \"The\" does not need its own line. "
            "Following the examples, \"Ultimate\" becomes \"Върховният\" and "
            "\"Orgasm\" becomes \"оргазъм\".\n\n"
            "Върховният\nОргазъм"
        )
        self.assertEqual(
            strip_translator_notes(noted),
            "Върховният\nОргазъм",
        )
        self.assertEqual(
            strip_translator_notes("Върховният\nОргазъм"),
            "Върховният\nОргазъм",
        )

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return []

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [{"message": {"content": noted}}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_metadata_field(
            "The\nUltimate\nOrgasm",
            kind="caption",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        self.assertEqual(out, "Върховният\nОргазъм")

    def test_caption_translation_uses_sonnet_5_6_without_the_title_token_cap(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return []

        config = ChatConfig(
            api_key="ant-key",
            provider="anthropic",
            model="claude-sonnet-5-5",
            max_tokens=4096,
        )
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "content": [{"type": "text", "text": "Върховният\nОргазъм"}]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        translate_metadata_field(
            "The\nUltimate\nOrgasm",
            kind="caption",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        caption_body = fake_session.post.call_args.kwargs["json"]
        self.assertEqual(caption_body["model"], "claude-sonnet-5-6")
        self.assertEqual(caption_body["max_tokens"], 4096)

        translate_metadata_field(
            "The Ultimate Orgasm",
            kind="title",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        title_body = fake_session.post.call_args.kwargs["json"]
        self.assertEqual(title_body["model"], "claude-sonnet-5-5")
        self.assertEqual(title_body["max_tokens"], 256)

        configured = ChatConfig(
            api_key="ant-key",
            provider="anthropic",
            model="claude-sonnet-4-6",
            max_tokens=800,
            caption_model="claude-sonnet-5-5",
            caption_max_tokens=640,
        )
        translate_metadata_field(
            "The\nUltimate\nOrgasm",
            kind="caption",
            index=FakeIndex(),
            config=configured,
            session=fake_session,
        )
        configured_body = fake_session.post.call_args.kwargs["json"]
        self.assertEqual(configured_body["model"], "claude-sonnet-5-5")
        self.assertEqual(configured_body["max_tokens"], 640)

    def test_caption_sentence_case_is_retried_when_english_is_title_case(self) -> None:
        from catalog_parser.translation.index import CorpusHit
        from catalog_parser.translation.rag_translate import caption_case_rejected

        self.assertTrue(
            caption_case_rejected(
                "How to Handle\na Toxic\nRelationship?",
                "Как да се справим\nс токсична\nвръзка?",
            )
        )
        self.assertFalse(
            caption_case_rejected(
                "How to Handle\na Toxic\nRelationship?",
                "Как да се Справим\nс Токсична\nВръзка?",
            )
        )
        self.assertFalse(
            caption_case_rejected(
                "How to handle a toxic relationship?",
                "Как да се справим с токсична връзка?",
            )
        )

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return []

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        sentence = MagicMock()
        sentence.status_code = 200
        sentence.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "Как да се справим\nс токсична\nвръзка?"
                    }
                }
            ]
        }
        titled = MagicMock()
        titled.status_code = 200
        titled.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": "Как да се Справим\nс Токсична\nВръзка?"
                    }
                }
            ]
        }
        fake_session = MagicMock()
        fake_session.post.side_effect = [sentence, titled]

        out = translate_metadata_field(
            "How to Handle\na Toxic\nRelationship?",
            kind="caption",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        self.assertEqual(out, "Как да се Справим\nс Токсична\nВръзка?")
        self.assertEqual(fake_session.post.call_count, 2)
        retry_user = fake_session.post.call_args_list[1].kwargs["json"]["messages"][1][
            "content"
        ]
        self.assertIn("sentence case", retry_user)
        self.assertIn("Как да се справим", retry_user)

    def test_caption_sentence_case_is_kept_after_retries(self) -> None:
        from catalog_parser.translation.index import CorpusHit

        class FakeIndex:
            def retrieve(self, query_en: str, k: int = 8) -> list[CorpusHit]:
                return []

        config = OpenAIChatConfig(api_key="test-key", model="gpt-4o-mini")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "choices": [
                {"message": {"content": "Как да се справим\nс токсична\nвръзка?"}}
            ]
        }
        fake_session = MagicMock()
        fake_session.post.return_value = fake_response

        out = translate_metadata_field(
            "How to Handle\na Toxic\nRelationship?",
            kind="caption",
            index=FakeIndex(),
            config=config,
            session=fake_session,
        )
        self.assertEqual(out, "Как да се справим\nс токсична\nвръзка?")
        self.assertEqual(fake_session.post.call_count, 3)


if __name__ == "__main__":
    unittest.main()
