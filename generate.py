import os, re, sys, time, wave
import numpy as np
import torch
from huggingface_hub import hf_hub_download
from pocket_tts import TTSModel
import tokenizers as _tk
if not hasattr(_tk.Tokenizer, "get_vocab_size"):
    _tk.Tokenizer.get_vocab_size = lambda self, with_added_tokens=True: len(self.get_vocab(with_added_tokens))

PRESETS = {
    "alba": "hf://kyutai/tts-voices/alba-mackenna/casual.wav",
    "marius": "hf://kyutai/tts-voices/voice-donations/Selfie.wav",
    "javert": "hf://kyutai/tts-voices/voice-donations/Butter.wav",
    "jean": "hf://kyutai/tts-voices/ears/p010/freeform_speech_01_enhanced.wav",
}

def main():
    voice = os.environ["VOICE"].strip()
    text = os.environ["TEXT"].strip()[:500]
    # تطبيع الهمزات: مفردات الموديل ما فيهاش أ/إ
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    torch.set_num_threads(os.cpu_count() or 4)

    weights = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/model.safetensors")
    tokenizer = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/tokenizer.json")
    cfg = open("egyptian.yaml").read().replace("WEIGHTS_PATH", weights).replace("TOKENIZER_PATH", tokenizer)
    open("egyptian_local.yaml", "w").write(cfg)
    model = TTSModel.load_model(config="egyptian_local.yaml")

    if voice.startswith("clone:"):
        name = os.path.basename(voice[6:].strip())
        ref = os.path.join("voices", name)
        if not os.path.isfile(ref):
            sys.exit(f"ملف الصوت مش موجود: {ref}")
    else:
        ref = PRESETS.get(voice, PRESETS["alba"])

    state = model.get_state_for_audio_prompt(ref)
    t0 = time.time()
    audio = model.generate_audio(state, text)
    gen = time.time() - t0
    dur = len(audio) / model.sample_rate
    print(f"audio {dur:.2f}s generation {gen:.2f}s RTF {gen/dur:.3f}")

    os.makedirs("outputs", exist_ok=True)
    out = os.environ.get("OUT", "outputs/out.wav")
    pcm = (np.clip(audio.numpy(), -1, 1) * 32767).astype(np.int16)
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(model.sample_rate)
        w.writeframes(pcm.tobytes())
    print("saved", out)

if __name__ == "__main__":
    main()
