import os, time, wave
import numpy as np
import torch
from huggingface_hub import hf_hub_download
from pocket_tts import TTSModel

TEXT = "انا كنت نازل السوق اجيب طلبات البيت, ولقيت الدنيا زحمة على الاخر. قلت اعدي على صاحبي اشرب معاه قهوة, قعدنا نتكلم ونضحك لحد ما الوقت سرقنا, ورجعت البيت على المغرب وانا مبسوط اوي."

def main():
    threads = int(os.environ.get("THREADS", os.cpu_count() or 4))
    torch.set_num_threads(threads)
    print(f"CPU cores visible: {os.cpu_count()} | torch threads: {threads}")
    weights = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/model.safetensors")
    tokenizer = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/tokenizer.json")
    with open("egyptian.yaml") as f:
        cfg = f.read().replace("WEIGHTS_PATH", weights).replace("TOKENIZER_PATH", tokenizer)
    open("egyptian_local.yaml", "w").write(cfg)

    t0 = time.time()
    model = TTSModel.load_model(config="egyptian_local.yaml")
    print(f"Model load: {time.time()-t0:.2f}s")

    t0 = time.time()
    ref = hf_hub_download("lookbe/pocket-tts-6l", "afrikaans/Charne.wav")
    state = model.get_state_for_audio_prompt(ref)
    print(f"Reference encode: {time.time()-t0:.2f}s")

    for i in range(3):
        t0 = time.time()
        audio = model.generate_audio(state, TEXT)
        gen = time.time() - t0
        dur = len(audio) / model.sample_rate
        print(f"Run {i+1}: audio {dur:.2f}s | generation {gen:.2f}s | RTF {gen/dur:.3f} | {dur/gen:.2f}x realtime")
        if i == 0:
            pcm = (np.clip(audio.numpy(), -1, 1) * 32767).astype(np.int16)
            with wave.open("sample.wav", "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(model.sample_rate)
                w.writeframes(pcm.tobytes())

if __name__ == "__main__":
    main()
