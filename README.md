# Egyptian TTS CPU Benchmark — See AI

قياس سرعة نموذج مصري مستنسِخ (105,487,042 معامل، مبني على Kyutai Pocket TTS،
الأوزان من `lookbe/pocket-tts-6l` مجلد `egyptian/` وتُنزَّل وقت التشغيل،
ليست موجودة في هذا المستودع).

## التشغيل
- على GitHub: تبويب **Actions** ← **Egyptian TTS CPU Benchmark** ← **Run workflow**.
  يقيس على كل الأنوية ثم 4 خيوط ثم خيط واحد، ويطبع RTF وسرعة الزمن الحقيقي،
  والعينة الصوتية في Artifacts.
- محليًا:
  ```
  pip install torch --index-url https://download.pytorch.org/whl/cpu
  pip install pocket-tts huggingface_hub numpy
  python benchmark.py
  ```

النص المقاس: جملة السوق والقهوة بالمصري من غير تشكيل.
RTF أقل من 1 يعني أسرع من الزمن الحقيقي.
