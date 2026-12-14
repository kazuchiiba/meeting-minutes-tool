"""音声ファイルの読み込み (transcribe.py / diarize.py 共通)。

faster-whisper 内蔵のデコーダは PyAV のバージョン差で壊れることがあるので、
ここで 16kHz モノラル float32 に変換してから渡す。ffmpeg 不要。
"""

from pathlib import Path

import av
import numpy as np

from errors import ToolError, code_of

SAMPLE_RATE = 16000


def load_audio(path: Path) -> np.ndarray:
    """録音を読む。見つからない・読めないときは、理由の分かるエラーで止める。"""
    try:
        return decode(path)
    except FileNotFoundError:
        raise ToolError("U101") from None
    except (av.FFmpegError, IndexError, ValueError) as e:  # 形式が違う、音声が入っていない、1つも読めなかった
        if code_of(e) != "A101" or isinstance(e, PermissionError):  # メモリ不足・ほかのアプリが使用中など、録音のせいではないもの
            raise
        raise ToolError("U102") from e


def decode(path: Path) -> np.ndarray:
    container = av.open(str(path))
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    chunks = []
    for frame in container.decode(audio=0):
        for out in resampler.resample(frame):
            chunks.append(out.to_ndarray().reshape(-1))
    for out in resampler.resample(None):
        chunks.append(out.to_ndarray().reshape(-1))
    container.close()
    return np.concatenate(chunks).astype(np.float32)


def read_windows(audio: Path, windows: list[dict]):
    """区間の音声を1つずつ返す。録音全体はメモリに載せない（長い録音でメモリが足りなくなるため）。"""
    with av.open(str(audio)) as container:
        stream = container.streams.audio[0]
        for w in windows:
            container.seek(int(max(0, w["start"] - 1) / stream.time_base), stream=stream)
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
            parts, first = [], None
            for frame in container.decode(stream):
                first = frame.time if first is None else first
                parts += [out.to_ndarray().reshape(-1) for out in resampler.resample(frame)]
                if frame.time > w["end"] + 0.2:
                    break
            offset = int((w["start"] - first) * SAMPLE_RATE)
            yield np.concatenate(parts)[offset:offset + int((w["end"] - w["start"]) * SAMPLE_RATE)]
