"""pyannote で話者分離し、transcribe.py の結果に話者を付ける。

事前準備:
    Hugging Face で使うモデルの利用規約に同意し、トークン(read)を `hf auth login` で保存する
    (または環境変数 HF_TOKEN に設定する)。
      4.x：https://huggingface.co/pyannote/speaker-diarization-community-1
      3.1：https://huggingface.co/pyannote/speaker-diarization-3.1 と https://huggingface.co/pyannote/segmentation-3.0

使い方:
    .venv-diar4/Scripts/python src/diarize.py INPUT/xxx.m4a --model 4.x --pipeline pyannote/speaker-diarization-community-1 --pyannote 4 [--speakers N] [--step 0.1]
    .venv-diar/Scripts/python src/diarize.py INPUT/xxx.m4a --model 3.1 --pipeline pyannote/speaker-diarization-3.1 --pyannote 3 [--speakers N] [--step 0.1] [--min-cluster-size N]
    (pyannote は faster-whisper と依存が衝突し、3 と 4 も同居できないので、モデルごとに専用の環境で動かす)
    --model / --pipeline / --pyannote / --step / --min-cluster-size は、run_pipeline.py から実行すると setting/setting.xlsx の値
    （「話者分離モデル一覧」シートなど。REQ-V12）が渡される。
    pyannote.audio 4 は利用状況（音声の長さ・人数など）を開発元に送る作りなので、必ず止める（REQ-D02）。

入力: transcripts/<name>.json (transcribe.py の出力)
出力 (transcripts/ 配下):
    <name>.diarization.json  話者区間の生データ
    <name>.speakers.txt      [時刻] SPEAKER_xx: テキスト (議事録作成の入力に使う)
    <name>.meta.json         話者分離の設定・処理時間（工程別）を追記
"""

import argparse
import json
import os
import time
from pathlib import Path

os.environ["PYANNOTE_METRICS_ENABLED"] = "0"  # 利用状況の送信を止める。pyannote を読み込む前に入れる（REQ-D02）

import torch  # noqa: E402
from pyannote.audio import Pipeline  # noqa: E402

from audio_io import SAMPLE_RATE, load_audio  # noqa: E402
from diar_timing import DEFAULT_STEP, StageTimer, configure, set_step  # noqa: E402
from errors import ToolError, step_main  # noqa: E402
from merge_speakers import first_path, first_result, merge, write_work  # noqa: E402
from paths import transcript_stem  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "transcripts"


def load_pipeline(pipeline_name: str, version: int, step: float, min_cluster_size: int | None):
    """モデルを読み込んで設定する。(pipeline, 実際に使う最低特徴量数。pyannote 4 にはないので None) を返す。

    読み込み方は pyannote の版で決める（REQ-V12）。
    """
    token = os.environ.get("HF_TOKEN") or True  # なければ `hf auth login` で保存したトークンを使う
    if version == 3:
        pipeline = Pipeline.from_pretrained(pipeline_name, use_auth_token=token)
        if pipeline is None:  # pyannote 3 は、利用の許可がないときに例外を出さず None を返す
            raise ToolError("S202")
        min_cluster_size = configure(pipeline, step, min_cluster_size)
    else:
        pipeline = Pipeline.from_pretrained(pipeline_name, token=token)
        set_step(pipeline, step)
        min_cluster_size = None
    pipeline.to(torch.device("cpu"))
    return pipeline, min_cluster_size


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("audio", type=Path)
    parser.add_argument("--model", required=True, help="話者分離のモデルの名前（「話者分離モデル一覧」の名前。記録用）")
    parser.add_argument("--pipeline", required=True, help="モデルの呼び出し名（Hugging Face の名前）")
    parser.add_argument("--pyannote", type=int, choices=(3, 4), required=True, help="pyannote の版（実行する環境と合わせる）")
    parser.add_argument("--speakers", type=int, default=None, help="参加人数が分かっていれば指定")
    parser.add_argument("--name", default=None, help="出力先の名前（既定は音声ファイル名。比較用に分けるときに使う）")
    parser.add_argument("--step", type=float, default=DEFAULT_STEP, help="窓をずらす幅（窓の長さ 10秒に対する割合）")
    parser.add_argument("--min-cluster-size", type=int, default=None, help="1話者あたりの最低特徴量数（3.1 だけ。省略時はずらし幅から自動）")
    args = parser.parse_args()

    stem = transcript_stem(args.name or args.audio.stem)

    started = time.time()
    pipeline, min_cluster_size = load_pipeline(args.pipeline, args.pyannote, args.step, args.min_cluster_size)
    waveform = torch.from_numpy(load_audio(args.audio)).unsqueeze(0)
    timer = StageTimer()
    result = pipeline({"waveform": waveform, "sample_rate": SAMPLE_RATE}, num_speakers=args.speakers, hook=timer)
    # pyannote 4 は複数の結果をまとめて返す。3 と同じ、発言の重なりを含む区間を使う
    diarization = result if args.pyannote == 3 else result.speaker_diarization
    elapsed = time.time() - started
    stages = {"モデル・音声の読み込み": round(timer.started - started, 1), **timer.stages}

    turns = [
        {"start": round(turn.start, 2), "end": round(turn.end, 2), "speaker": spk}
        for turn, _, spk in diarization.itertracks(yield_label=True)
    ]
    Path(f"{stem}.diarization.json").write_text(json.dumps(turns, ensure_ascii=False, indent=1), encoding="utf-8")

    if first_path(stem).exists():  # 話者分離だけをやり直すとき：③で直した文ではなく、①の結果に話者を付ける
        write_work(stem, first_result(stem))
    merge(stem)

    meta_path = Path(f"{stem}.meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["diarization"] = {
        "model": args.model,
        "tool": args.pipeline,
        "num_speakers": args.speakers,
        "segmentation_step": args.step,
        "min_cluster_size": min_cluster_size,
        "detected_speakers": sorted({t["speaker"] for t in turns}),
        "elapsed_sec": round(elapsed, 1),
        "stages_sec": stages,
    }
    meta["note"] = "話者は SPEAKER_xx の記号。氏名との対応は未付与。文字起こしは無修正。"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"done: {len(turns)} turns, speakers={meta['diarization']['detected_speakers']}, {elapsed / 60:.1f} min")


if __name__ == "__main__":
    step_main(main)
