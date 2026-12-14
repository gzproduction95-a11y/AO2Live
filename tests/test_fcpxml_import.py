from fractions import Fraction as F
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sessionconvert.fcpxml_import import list_fcpxml_projects, read_fcpxml
from sessionconvert.media import ConversionError


class FCPXMLReaderTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def xml(self, projects, resources='', *, bundle=False):
        if bundle:
            path = self.directory / 'Edit.fcpxmld'
            path.mkdir(exist_ok=True)
            document = path / 'Info.fcpxml'
        else:
            document = path = self.directory / 'Edit.fcpxml'
        document.write_text(
            f'<?xml version="1.0"?><!DOCTYPE fcpxml><fcpxml version="1.10">'
            f'<resources><format id="format" frameDuration="1001/30000s"/>{resources}</resources>'
            f'{projects}</fcpxml>', encoding='utf-8',
        )
        return path

    @staticmethod
    def project(spine, *, name='Edit', timing='duration="20s"'):
        return f'<project name="{name}"><sequence format="format" {timing}><spine>{spine}</spine></sequence></project>'

    @staticmethod
    def clips(manifest):
        return {clip['name']: clip for track in manifest['tracks'] for clip in track['clips']}

    def test_bundle_selection_with_duplicate_names_and_original_media(self):
        first = self.project('<asset-clip ref="unused" duration="1s"/>')
        second = self.project('<asset-clip ref="a" name="Line 2" audioRole="Dialogue.Host" duration="1s"/>',
                              timing='duration="23/2s"')
        path = self.xml(f'<library><event name="Day 1">{first}</event><event name="Day 2">{second}</event></library>',
                        '<asset id="a" name="Voice" hasAudio="1"><media-rep kind="proxy-media" src="proxy.wav"/>'
                        '<media-rep kind="original-media" src="Audio%20Room.wav"/></asset>', bundle=True)
        (path / 'Audio Room.wav').touch()
        self.assertEqual(list_fcpxml_projects(path), [
            dict(id='project-1', name='Edit', event='Day 1', duration=F(20)),
            dict(id='project-2', name='Edit', event='Day 2', duration=F(23, 2)),
        ])
        with self.assertRaisesRegex(ConversionError, 'select'):
            read_fcpxml(path)
        with self.assertRaisesRegex(ConversionError, 'project-9'):
            read_fcpxml(path, 'project-9')
        manifest = read_fcpxml(path, 'project-2')
        self.assertEqual(len(manifest['sources']), 1)
        self.assertEqual(Path(manifest['sources'][0]['path']), (path / 'Audio Room.wav').resolve())
        self.assertEqual(manifest['tracks'][0]['role'], 'Dialogue.Host')
        self.assertEqual(manifest['end'], F(23, 2))
        self.assertFalse(manifest['issues'])

    def test_timecode_anchored_secondary_storyline_and_jl_cut(self):
        start = F(17982 * 1001, 30000)
        path = self.xml(self.project(f'''
          <gap offset="{start}s" start="3600s" duration="5s">
            <spine offset="3602s" lane="-1">
              <asset-clip ref="a" name="Later" offset="0s" start="1001s" duration="1s" audioRole="Music.Live"/>
              <asset-clip ref="a" name="After" start="1003s" duration="1s" audioRole="Music.Live"/>
            </spine>
          </gap>
          <asset-clip ref="a" name="J cut" offset="{start+5}s" start="1001s" duration="1s"
                      audioStart="48047999/48000s" audioDuration="2s" audioRole="Dialogue.Lav"/>
          <gap offset="{start+6}s" duration="14s"/>
        ''', timing=f'tcStart="{start}s" tcFormat="DF" duration="20s"'),
            '<asset id="a" start="1000s" duration="10s" name="Original" src="file:///original.mov" '
            'hasAudio="1" audioSources="1" audioChannels="2"/>')
        manifest = read_fcpxml(path)
        clips = self.clips(manifest)
        self.assertEqual(manifest['time_reference']['frames'], 17982)
        self.assertEqual(manifest['time_reference']['position'], start)
        self.assertTrue(manifest['time_reference']['drop'])
        self.assertEqual((manifest['start'], manifest['end']), (start, start + 20))
        self.assertEqual((clips['Later']['time'], clips['Later']['offset']), (start + 2, F(1)))
        self.assertEqual((clips['After']['time'], clips['After']['offset']), (start + 3, F(3)))
        self.assertEqual((clips['J cut']['time'], clips['J cut']['offset'], clips['J cut']['duration']),
                         (start + 5 - F(1, 48000), 1 - F(1, 48000), F(2)))
        self.assertEqual(len(manifest['sources']), 1)

    def test_contained_audio_is_trimmed_while_anchor_keeps_its_span(self):
        path = self.xml(self.project('''
          <clip name="Edited line" offset="2s" start="5s" duration="2s" audioStart="4s" audioDuration="4s">
            <audio ref="a" offset="0s" start="10s" duration="20s" role="Dialogue.Host"/>
            <audio ref="a" name="Attached" offset="8s" start="11s" duration="4s" lane="-1" role="Music.Edit"/>
          </clip>
        '''), '<asset id="a" start="10s" duration="20s" src="Audio.wav" hasAudio="1"/>')
        clips = self.clips(read_fcpxml(path))
        self.assertEqual((clips['Edited line']['time'], clips['Edited line']['offset'], clips['Edited line']['duration']),
                         (F(1), F(4), F(4)))
        self.assertEqual((clips['Attached']['time'], clips['Attached']['offset'], clips['Attached']['duration']),
                         (F(5), F(1), F(4)))

    def test_channels_stream_role_and_volume(self):
        path = self.xml(self.project('''
          <asset-clip ref="stereo" name="Interview" offset="0s" duration="3s">
            <adjust-volume amount="-3dB"/>
            <audio-channel-source srcCh="1" role="Dialogue.Host">
              <adjust-volume><param name="amount" value="-3dB"><fadeIn type="linear" duration="1s"/></param></adjust-volume>
            </audio-channel-source>
            <audio-channel-source srcCh="2" role="Dialogue.Guest" enabled="0"/>
          </asset-clip>
          <audio ref="multiple" srcID="2" srcCh="1,2" role="Music.Live" name="Recorder" offset="4s" duration="3s"/>
          <asset-clip ref="multiple" srcEnable="video" offset="7s" duration="1s"/>
          <asset-clip ref="multiple" enabled="0" offset="8s" duration="2s"/>
        '''), '<asset id="stereo" src="interview.mov" hasAudio="1" audioChannels="2" audioSources="1"/>'
            '<asset id="multiple" src="bundle.mov" hasAudio="1" audioSources="2"/>')
        manifest = read_fcpxml(path)
        clips = self.clips(manifest)
        self.assertEqual(set(clips), {'Interview', 'Recorder'})
        self.assertAlmostEqual(clips['Interview']['gain'], 10 ** (-6 / 20))
        self.assertEqual(clips['Interview']['fade_in'], F(1))
        self.assertEqual(manifest['sources'][clips['Interview']['source']]['channel'], 0)
        group = manifest['sources'][clips['Recorder']['source']]
        self.assertEqual(group['audio_stream'], 1)
        self.assertEqual([manifest['sources'][i]['channel'] for i in group['channels']], [0, 1])
        self.assertTrue(all(manifest['sources'][i]['audio_stream'] == 1 for i in group['channels']))
        self.assertFalse(manifest['issues'])

    def test_program_reports_complex_audio_and_proxy_only(self):
        path = self.xml(self.project('''
          <asset-clip ref="a" name="Remapped" offset="0s" duration="2s"><timeMap/></asset-clip>
          <asset-clip ref="a" name="Processed" offset="2s" duration="2s"><filter-audio ref="effect"/></asset-clip>
          <asset-clip ref="multi" name="Unknown stream" offset="4s" duration="2s"/>
          <asset-clip ref="proxy" name="Missing original" offset="6s" duration="2s"/>
          <ref-clip ref="nested" name="Compound" offset="8s" duration="2s"/>
          <asset-clip ref="video" name="Visual effect" offset="10s" duration="2s"><timeMap/></asset-clip>
        '''), '<asset id="a" src="voice.wav" hasAudio="1"/>'
            '<asset id="multi" src="multiple.mov" hasAudio="1" audioSources="2"/>'
            '<asset id="proxy" hasAudio="1"><media-rep kind="proxy-media" src="proxy.wav"/></asset>'
            '<media id="nested"><sequence><spine><asset-clip ref="a" duration="1s"/></spine></sequence></media>'
            '<asset id="video" src="picture.mov" hasVideo="1"/>')
        manifest = read_fcpxml(path)
        self.assertEqual([(i['severity'], i['clip'], i['position']) for i in manifest['issues']], [
            ('blocking', 'Remapped', F(0)), ('dry_audio', 'Processed', F(2)),
            ('blocking', 'Unknown stream', F(4)), ('blocking', 'Missing original', F(6)),
            ('blocking', 'Compound', F(8)),
        ])
        self.assertEqual(set(self.clips(manifest)), {'Processed'})
        self.assertFalse(any(src['original'] == 'proxy.wav' for src in manifest['sources']))

    def test_asset_only_and_legacy_xml_are_rejected(self):
        path = self.xml('<event name="Assets"><asset-clip ref="a"/></event>')
        self.assertEqual(list_fcpxml_projects(path), [])
        with self.assertRaisesRegex(ConversionError, 'timeline project'):
            read_fcpxml(path)
        path.write_text('<xmeml/>')
        with self.assertRaisesRegex(ConversionError, 'xmeml'):
            list_fcpxml_projects(path)

    def test_original_fallback_cannot_bind_a_declared_same_name_proxy(self):
        proxy = self.directory / 'Proxy'
        proxy.mkdir()
        (proxy / 'camera.wav').touch()
        path = self.xml(self.project('<asset-clip ref="a" name="Picture sound" duration="1s"/>'),
                        '<asset id="a" hasAudio="1">'
                        '<media-rep kind="original-media" src="Original/camera.wav"/>'
                        '<media-rep kind="proxy-media" src="Proxy/camera.wav"/>'
                        '</asset>')
        manifest = read_fcpxml(path)
        self.assertEqual(manifest['issues'][0]['status'], 'proxy_only')
        self.assertEqual(manifest['tracks'], [])

    def test_external_dtd_is_not_required_or_used_to_read_entities(self):
        dtd = self.directory / 'external.dtd'
        dtd.write_text('<!ENTITY external "Do not read">')
        path = self.directory / 'Edit.fcpxml'
        path.write_text(f'<!DOCTYPE fcpxml SYSTEM "{dtd.as_uri()}"><fcpxml/>')
        self.assertEqual(list_fcpxml_projects(path), [])
        path.write_text(f'<!DOCTYPE fcpxml SYSTEM "{dtd.as_uri()}"><fcpxml>&external;</fcpxml>')
        with self.assertRaisesRegex(ConversionError, 'undefined entity'):
            list_fcpxml_projects(path)
