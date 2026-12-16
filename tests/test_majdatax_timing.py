"""检查发送给 MajdataViewX 的谱面与本地节奏条的计时是否一致。"""
import re

import pytest

from mra.render_preview import majdatax_record_payload
from mra.simai_parser import NoteType, parse_inote


def payload(folder, fumen):
    source = f"&first=-0.125\n&wholebpm=120\n&inote_5={fumen}\n"
    (folder / "maidata.txt").write_text(source, encoding="utf-8")
    (folder / "track.mp3").touch()
    _, _, play = majdatax_record_payload(folder, 5, folder, None)
    assert (folder / "maidata.txt").read_text(encoding="utf-8") == source
    assert play["Offset"] == -0.125
    return play["Fumen"]


def test_slide_waits_use_bpm_at_each_slide_head(tmp_path):
    fumen = ("{4}1-4[8:1##4:1],(210)4-1[2:1##1:1]/5-8[2:1##1:1],\n"
             "(180)1-5[2:1##8:1]*-6[240#4:1##180#8:1],E")
    converted = payload(tmp_path, fumen)
    waits = re.findall(r"\[([\d.]+)##", converted)
    assert [float(w) for w in waits] == pytest.approx([.25, 4/7, 4/7, 2/3, .25])

    def ends(text):
        notes, _, _ = parse_inote(text, 120)
        return [n.time_sec + n.duration_sec for n in notes if n.note_type == NoteType.SLIDE]

    assert ends(converted) == pytest.approx(ends(fumen), abs=1e-10)


def test_slide_waits_leave_seconds_comments_and_other_notes_alone(tmp_path):
    prefix = "(150){4}4-1[0.375##8:1],2h[2:1],3-6[120#4:1], || (210)1-4[2:1##4:1]\n"
    converted = payload(tmp_path, prefix + "4-1[2:1##8:1],E")
    assert converted.startswith(prefix)
    assert re.fullmatch(r"4-1\[0\.80*##8:1\],E", converted[len(prefix):])
