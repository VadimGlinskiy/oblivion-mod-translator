import contextlib
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from argparse import Namespace
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eet_tool  # noqa: E402


def esp(grup, edid, champ, original, trad='', index='1', status='0', comment=''):
    rows = [
        ('GRUP', grup), ('ID', '00000001'), ('EDID', edid), ('CHAMP', champ),
        ('ORIGINAL', original), ('TRADUIT', trad), ('PERSO', None),
        ('INDEX', index), ('STATUS', status), ('IDSTEXTE', '-1'),
        ('COMMENTAIRE', comment), ('ICON', '-1'),
    ]
    out = ['  <ESP>']
    for tag, val in rows:
        if val is None:
            out.append('    <%s />' % tag)
        else:
            out.append('    <%s>%s</%s>' % (tag, escape(val), tag))
    out.append('  </ESP>')
    return '\r\n'.join(out) + '\r\n'


def write_mod(path, blocks):
    body = '<?xml version="1.0" encoding="utf-8"?>\r\n<DocumentElement>\r\n' + ''.join(blocks) + '</DocumentElement>\r\n'
    path.write_bytes(b'\xef\xbb\xbf' + body.encode('utf-8'))


def run_silent(fn, *args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args)
    return buf.getvalue()


class EetToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        eet_tool._BDD_CACHE.clear()

    def tearDown(self):
        eet_tool._BDD_CACHE.clear()
        self.tmp.cleanup()

    def test_helpers(self):
        self.assertEqual(eet_tool.norm_text('  a\r\n b  '), 'a b')
        self.assertEqual(eet_tool.has_forbidden('её'), ['ё'])
        self.assertEqual(eet_tool.strip_noisy_comm('Book\nAudio : x\nMeshes : y\nSex : Женщина'),
                         'Book | Sex : Женщина')

    def test_index_and_selective_load(self):
        bdd = self.root / 'bdd.xml'
        bdd.write_text(
            '<DocumentElement>'
            '<BDD><GRUP>NPC_</GRUP><ID>1</ID><EDID>TestNPC</EDID><CHAMP>FULL</CHAMP>'
            '<ORIGINAL>Test NPC</ORIGINAL><TRADUIT>Тестовый НПС</TRADUIT></BDD>'
            '<BDD><GRUP>CELL</GRUP><ID>2</ID><EDID>TestCell</EDID><CHAMP>FULL</CHAMP>'
            '<ORIGINAL>Test Cell</ORIGINAL><TRADUIT>Тестовая ячейка</TRADUIT></BDD>'
            '<BDD><GRUP>NPC_</GRUP><ID>3</ID><EDID>Same</EDID><CHAMP>FULL</CHAMP>'
            '<ORIGINAL>Same</ORIGINAL><TRADUIT>Same</TRADUIT></BDD>'
            '<BDD><GRUP>BOOK</GRUP><ID>4</ID><EDID>Bad</EDID><CHAMP>DESC</CHAMP>'
            '<ORIGINAL>Bad book</ORIGINAL><TRADUIT>Плохая «книга»</TRADUIT></BDD>'
            '</DocumentElement>', encoding='utf-8')
        db = self.root / 'bdd.sqlite'
        eet_tool._index_bdd_file(bdd, db)
        exact, _, terms = eet_tool._load_bdd_dicts(db, need=('exact', 'terms'))
        self.assertEqual(exact[('NPC_', 'FULL', 'TestNPC', 'Test NPC')], 'Тестовый НПС')
        self.assertNotIn(('NPC_', 'FULL', 'Same', 'Same'), exact)
        self.assertNotIn(('BOOK', 'DESC', 'Bad', 'Bad book'), exact)  # forbidden glyph filtered
        self.assertEqual(terms['test npc'][1], 'Тестовый НПС')
        # second call is served from the memo cache
        self.assertIs(eet_tool._load_bdd_dicts(db, need=('exact', 'terms'))[0], exact)

    def test_prepare_apply_roundtrip(self):
        mod = self.root / 'mod.xml'
        work = self.root / 'work'
        blocks = [
            esp('INFO', 'InfoOne', 'NAM1', 'Hello & welcome, friend.'),
            esp('BOOK', 'BookOne', 'DESC', '<font face=1>Hi<br>there</font>'),
            esp('INFO', 'OldLine', 'NAM1', 'Old line', 'Старая строка!', status='98'),
            esp('DIAL', 'GREETING', 'FULL', 'GREETING'),
            esp('SCPT', 'ScriptOne', 'SCTX', 'scn ScriptOne'),
            esp('INFO', 'NeverTouch', 'NAM1', 'Never touch', 'Не трогать', status='-1'),
        ]
        write_mod(mod, blocks)
        run_silent(eet_tool.cmd_prepare, Namespace(
            mod_xml=str(mod), work=str(work), db=str(self.root / 'missing.sqlite'), chunk_words=4200))

        self.assertTrue((work / 'orig_backup.xml').exists())
        manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
        self.assertIn('dial_01', manifest['chunks'])
        self.assertIn('books_01', manifest['chunks'])
        self.assertEqual(manifest['status_issues'], 0)

        (work / 'out' / 'manual.json').write_text(json.dumps({
            '0': 'Привет и добро пожаловать, друг.',
            '1': '<font face=1>Привет<br>там</font>',
        }, ensure_ascii=False), encoding='utf-8')

        run_silent(eet_tool.cmd_apply, Namespace(mod_xml=str(mod), work=str(work), status=99, force=False))

        raw = mod.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(sum(1 for i, ch in enumerate(raw) if ch == 10 and raw[i - 1] != 13), 0)
        root = ET.fromstring(raw.decode('utf-8-sig'))
        esps = root.findall('ESP')
        self.assertEqual(esps[0].findtext('STATUS'), '99')
        self.assertEqual(esps[0].findtext('TRADUIT'), 'Привет и добро пожаловать, друг.')
        self.assertEqual(esps[0].findtext('ORIGINAL'), 'Hello & welcome, friend.')
        self.assertEqual(esps[1].findtext('STATUS'), '99')
        self.assertEqual(esps[1].findtext('TRADUIT'), '<font face=1>Привет<br>там</font>')
        self.assertEqual(esps[2].findtext('STATUS'), '98')
        self.assertEqual(esps[2].findtext('TRADUIT'), 'Старая строка!')
        self.assertEqual(esps[5].findtext('TRADUIT'), 'Не трогать')

        # apply without --status keeps the default 50 ("under review")
        run_silent(eet_tool.cmd_apply, Namespace(mod_xml=str(mod), work=str(work), status=50, force=False))
        esps = ET.fromstring(mod.read_bytes().decode('utf-8-sig')).findall('ESP')
        self.assertEqual(esps[0].findtext('STATUS'), '50')

    def _audit_fixture(self, blocks, translations, dial_allow=None):
        work = self.root / 'audit_work'
        work.mkdir(exist_ok=True)
        write_mod(work / 'orig_backup.xml', blocks)
        (work / 'out').mkdir(exist_ok=True)
        (work / 'out' / 'manual.json').write_text(json.dumps(translations, ensure_ascii=False), encoding='utf-8')
        if dial_allow is not None:
            (work / 'dial_allow.json').write_text(json.dumps(dial_allow), encoding='utf-8')
        return run_silent(eet_tool.run_audit, work)

    def test_audit_gender_and_book_tags(self):
        blocks = [
            esp('INFO', 'A', 'NAM1', 'x'),
            esp('QUST', 'B', 'CNAM', 'x'),
            esp('INFO', 'C', 'NAM1', 'x'),
            esp('BOOK', 'D', 'DESC', '<br>'),
        ]
        out = self._audit_fixture(blocks, {
            '0': 'Ты пришел сюда',
            '1': 'Я нашел улику',
            '2': 'Я сказал ему',       # NPC first person in INFO: not the PC
            '3': 'Без тега',
        })
        self.assertIn('Player-gender suspects: 2', out)
        self.assertIn('BOOK HTML mismatches : 1', out)
        self.assertIn('Missing translations : 0', out)

    def test_audit_dial_allow(self):
        blocks = [esp('DIAL', 'ModTopicX', 'FULL', 'ModTopicX')]
        out = self._audit_fixture(blocks, {})
        self.assertIn('Missing translations : 1', out)
        out = self._audit_fixture(blocks, {}, dial_allow=['ModTopicX'])
        self.assertIn('Missing translations : 0', out)


    def test_slice_all(self):
        mod = self.root / 'mod.xml'
        work = self.root / 'work'
        write_mod(mod, [esp('DIAL', 'TopicOne', 'FULL', 'A topic'),
                        esp('INFO', 'InfoOne', 'NAM1', 'Hello there.')])
        run_silent(eet_tool.cmd_prepare, Namespace(
            mod_xml=str(mod), work=str(work), db=str(self.root / 'missing.sqlite'), chunk_words=4200))
        (work / 'glossary.json').write_text(json.dumps({
            'hello': {'orig': 'Hello', 'ru': 'Привет', 'grup': 'TEST', 'sex': ''}}, ensure_ascii=False), encoding='utf-8')
        out = run_silent(eet_tool.cmd_slice_all, Namespace(work=str(work), db=str(self.root / 'missing.sqlite')))
        gl = (work / 'chunks' / 'dial_01_glossary.md').read_text(encoding='utf-8')
        self.assertIn('Hello -> Привет', gl)
        self.assertIn('slice-all: 1 chunks', out)

    def test_compact_dial_format(self):
        mod = self.root / 'mod.xml'
        work = self.root / 'work'
        write_mod(mod, [
            esp('DIAL', 'TopicOne', 'FULL', 'A topic'),
            esp('INFO', 'InfoOne', 'NAM1', 'Line one.',
                comment='Quest : ([01012964]AAAspReich25) Der Weg nach Lorenor\nNPC : Lathos Scramnini [01012958] (mod)\nSex : Женщина\nRace : Redguard\nEmotionType : Anger'),
            esp('INFO', 'InfoOne', 'SCTX', 'SetStage AAA 10\n; just a comment'),
            esp('INFO', 'InfoTwo', 'NAM1', 'Line two.',
                comment='Quest : ([01012964]AAAspReich25) Der Weg nach Lorenor\nNPC : A [1] (mod)\nNPC : B [2] (mod)\nEmotionType : Neutral'),
        ])
        run_silent(eet_tool.cmd_prepare, Namespace(
            mod_xml=str(mod), work=str(work), db=str(self.root / 'missing.sqlite'), chunk_words=4200))
        txt = (work / 'chunks' / 'dial_01.txt').read_text(encoding='utf-8')
        self.assertIn('## QUEST: AAAspReich25 Der Weg nach Lorenor', txt)
        self.assertIn('Lathos Scramnini | F | Redguard | Anger', txt)
        self.assertIn('MULTI (2 NPC) | Neutral:', txt)
        self.assertIn('SCTX: SetStage AAA 10', txt)
        self.assertNotIn('[01012958]', txt)
        self.assertNotIn('(mod)', txt)
        self.assertNotIn('Quest :', txt)
        self.assertNotIn('just a comment', txt)

    def test_ingest(self):
        work = self.root / 'work'
        (work / 'chunks').mkdir(parents=True)
        (work / 'chunks' / 'dial_01.keys.json').write_text(json.dumps([1, 2, 3]), encoding='utf-8')
        src = self.root / 'in.txt'
        src.write_text('[1] Первая\n[2] Вторая\nпродолжение\n[4] Лишняя\n', encoding='utf-8')
        out_path = self.root / 'out.json'
        out = run_silent(eet_tool.cmd_ingest, Namespace(
            work=str(work), chunk='dial_01', inp=str(src), out=str(out_path)))
        data = json.loads(out_path.read_text(encoding='utf-8'))
        self.assertEqual(data['1'], 'Первая')
        self.assertEqual(data['2'], 'Вторая\nпродолжение')
        self.assertEqual(data['4'], 'Лишняя')
        self.assertIn('missing 1', out)
        self.assertIn('extra 1', out)

    def test_tm_import_and_prepare(self):
        tm_mod = self.root / 'tm.xml'
        write_mod(tm_mod, [
            esp('NPC_', 'NpcOne', 'FULL', 'Test NPC', 'Тестовый НПС', status='50'),
            esp('INFO', 'InfoOne', 'NAM1', 'Hello there', 'Ты пришел', status='50'),
            esp('NPC_', 'NpcTwo', 'FULL', 'Untranslated', 'Untranslated', status='50'),
            esp('NPC_', 'NpcThree', 'FULL', 'Bad glyph', 'Плохо ё', status='50'),
            esp('NPC_', 'NpcFour', 'FULL', 'Not yet', 'Пока нет', status='0'),
        ])
        tm_db = self.root / 'tm.sqlite'
        run_silent(eet_tool.cmd_tm_import, Namespace(mod_xml=str(tm_mod), db=str(tm_db), min_status=50))

        mod = self.root / 'mod.xml'
        work = self.root / 'work'
        write_mod(mod, [esp('NPC_', 'NpcOne', 'FULL', 'Test NPC'),
                        esp('INFO', 'InfoOne', 'NAM1', 'Hello there')])
        run_silent(eet_tool.cmd_prepare, Namespace(
            mod_xml=str(mod), work=str(work), db=str(self.root / 'missing.sqlite'),
            tm=str(tm_db), chunk_words=4200))
        tm_auto = json.loads((work / 'out' / '_tm_auto.json').read_text(encoding='utf-8'))
        bdd_auto = json.loads((work / 'out' / '_bdd_auto.json').read_text(encoding='utf-8'))
        manifest = json.loads((work / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(tm_auto), 1)
        self.assertEqual(list(tm_auto.values())[0], 'Тестовый НПС')
        self.assertEqual(bdd_auto, {})
        self.assertEqual(manifest['tm_auto'], 1)
        self.assertEqual(manifest['tm_skipped'], 1)

    def test_fix(self):
        work = self.root / 'work'
        (work / 'out').mkdir(parents=True)
        p = work / 'out' / 'manual.json'
        p.write_text(json.dumps({
            '1': 'Её «книга» — здесь…',
            '2': '<font face=1>Ёлка<br>Текст  с  двумя пробелами !</font>',
        }, ensure_ascii=False), encoding='utf-8')
        out = run_silent(eet_tool.cmd_fix, Namespace(work=str(work), dry_run=False))
        data = json.loads(p.read_text(encoding='utf-8'))
        self.assertEqual(data['1'], 'Ее "книга" - здесь...')
        self.assertEqual(data['2'], '<font face=1>Елка<br>Текст с двумя пробелами!</font>')
        self.assertIn('fix: 1 files, 2 entries', out)

        p.write_text(json.dumps({'1': 'Её «книга»'}, ensure_ascii=False), encoding='utf-8')
        run_silent(eet_tool.cmd_fix, Namespace(work=str(work), dry_run=True))
        self.assertIn('Её', p.read_text(encoding='utf-8'))

    def test_gender_speaker_sex(self):
        blocks = [
            esp('INFO', 'MaleNpc', 'NAM1', 'x', comment='NPC : A | Sex : Мужчина'),
            esp('INFO', 'FemaleNpc', 'NAM1', 'x', comment='NPC : B | Sex : Женщина'),
            esp('INFO', 'MultiNpc', 'NAM1', 'x', comment='NPC : A | NPC : B'),
            esp('INFO', 'UnknownNpc', 'NAM1', 'x'),
            esp('INFO', 'ToPc', 'NAM1', 'x'),
            esp('QUST', 'Journal', 'CNAM', 'x'),
        ]
        out = self._audit_fixture(blocks, {
            '0': 'Я пытался помочь',
            '1': 'Я пытался помочь',
            '2': 'Я пытался помочь',
            '3': 'Я пытался помочь',
            '4': 'Ты пришел сюда',
            '5': 'Я нашел улику',
        })
        self.assertIn('Player-gender suspects: 4', out)

    def test_glossary_title_length_warnings(self):
        work = self.root / 'audit_work'
        work.mkdir()
        write_mod(work / 'orig_backup.xml', [
            esp('INFO', 'A', 'NAM1', 'The Imperial Legion is here and this is a long original line.'),
            esp('INFO', 'B', 'NAM1', 'The Imperial Legion is here.'),
            esp('QUST', 'TitleQuest', 'FULL', 'A Knife in the Dark'),
            esp('INFO', 'C', 'NAM1', 'Read A Knife in the Dark tonight.'),
            esp('INFO', 'D', 'NAM1', 'This original line is definitely long enough.'),
        ])
        (work / 'out').mkdir()
        (work / 'out' / 'manual.json').write_text(json.dumps({
            '0': 'Легион здесь, и это очень длинная русская строка, которая растянулась намного сильнее оригинала и продолжается дальше.',
            '1': 'Имперский легион здесь.',
            '2': 'Нож в ночи',
            '3': 'Прочти это сегодня вечером.',
            '4': 'Коротко.',
        }, ensure_ascii=False), encoding='utf-8')
        (work / 'glossary.json').write_text(json.dumps({
            'imperial legion': {'orig': 'Imperial Legion', 'ru': 'Имперский легион', 'grup': 'FACT', 'sex': ''},
        }, ensure_ascii=False), encoding='utf-8')
        out = run_silent(eet_tool.run_audit, work)
        self.assertIn('Glossary drift WARN : 1', out)
        self.assertIn('Title mismatch WARN : 1', out)
        self.assertIn('Long INFO lines WARN: 1', out)


    def test_ingest_all(self):
        work = self.root / 'work'
        (work / 'chunks').mkdir(parents=True)
        (work / 'chunks' / 'dial_01.keys.json').write_text(json.dumps([1, 2]), encoding='utf-8')
        (work / 'chunks' / 'dial_02.keys.json').write_text(json.dumps([3]), encoding='utf-8')
        ans = self.root / 'answers'
        ans.mkdir()
        (ans / 'dial_01.txt').write_text('[1] Один\n[2] Два\n', encoding='utf-8')
        (ans / 'dial_02.txt').write_text('[3] Три\n', encoding='utf-8')
        out = run_silent(eet_tool.cmd_ingest_all, Namespace(work=str(work), in_dir=str(ans)))
        self.assertEqual(json.loads((work / 'out' / 'dial_01.json').read_text(encoding='utf-8'))['2'], 'Два')
        self.assertEqual(json.loads((work / 'out' / 'dial_02.json').read_text(encoding='utf-8'))['3'], 'Три')
        self.assertIn('ingest-all: 2 files, 3 entries', out)

    def test_apply_fix_flag(self):
        mod = self.root / 'mod.xml'
        work = self.root / 'work'
        write_mod(mod, [esp('INFO', 'InfoOne', 'NAM1', 'Hello there.')])
        run_silent(eet_tool.cmd_prepare, Namespace(
            mod_xml=str(mod), work=str(work), db=str(self.root / 'missing.sqlite'), chunk_words=4200))
        (work / 'out' / 'manual.json').write_text(json.dumps({'0': 'Привет !'}, ensure_ascii=False), encoding='utf-8')
        with self.assertRaises(SystemExit):
            run_silent(eet_tool.cmd_apply, Namespace(
                mod_xml=str(mod), work=str(work), status=50, force=False, fix=False))
        run_silent(eet_tool.cmd_apply, Namespace(
            mod_xml=str(mod), work=str(work), status=50, force=False, fix=True))
        esps = ET.fromstring(mod.read_bytes().decode('utf-8-sig')).findall('ESP')
        self.assertEqual(esps[0].findtext('TRADUIT'), 'Привет!')
        self.assertEqual(esps[0].findtext('STATUS'), '50')


if __name__ == '__main__':
    unittest.main()
