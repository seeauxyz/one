/* مشغّل TinyASR (Telegram، Apache-2.0) — بيتبني في جلسة GitHub Actions
   مع مكتبة dkaraush/tinyasr، وبيطبع كلمات بتوقيتاتها JSON على stdout.
   usage: asr_run ar.tzf silero_vad.onnx audio.f32 [lang] [threads] */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "tinyasr.h"
static double now(void){struct timespec ts;clock_gettime(CLOCK_MONOTONIC,&ts);return ts.tv_sec+ts.tv_nsec/1e9;}
int main(int argc,char**argv){
  if(argc<4){fprintf(stderr,"usage: run ar.tzf vad.onnx audio.f32 [lang] [threads]\n");return 2;}
  const char*lang=argc>4?argv[4]:"ar";
  int threads=argc>5?atoi(argv[5]):4;
  char err[1024]={0};
  double t0=now();
  tinyasr_models*m=tinyasr_load_file(argv[1],argv[2],err,sizeof err);
  if(!m){fprintf(stderr,"load failed: %s\n",err);return 1;}
  double tload=now()-t0;
  fprintf(stderr,"version=%u langs:",tinyasr_version());
  for(uint32_t i=0;i<tinyasr_lang_count(m);i++)fprintf(stderr," %s",tinyasr_lang(m,i));
  fprintf(stderr,"\nload_sec=%.3f\n",tload);
  tinyasr_set_threads(m,threads);
  FILE*f=fopen(argv[3],"rb"); if(!f){perror("audio");return 1;}
  fseek(f,0,SEEK_END); long bytes=ftell(f); fseek(f,0,SEEK_SET);
  size_t n=bytes/sizeof(float); float*pcm=malloc(bytes);
  if(fread(pcm,1,bytes,f)!=(size_t)bytes){fprintf(stderr,"read fail\n");return 1;}
  fclose(f);
  tinyasr_file*file=tinyasr_file_new(m,lang,0,err,sizeof err);
  if(!file){fprintf(stderr,"file_new failed lang=%s: %s\n",lang,err);return 1;}
  double t1=now();
  size_t chunk=16000; /* 1s */
  for(size_t off=0;off<n;off+=chunk){
    size_t c=n-off<chunk?n-off:chunk;
    tinyasr_file_push(file,pcm+off,c);
    const char*j; while((j=tinyasr_file_next(file))!=NULL) printf("%s\n",j);
  }
  tinyasr_file_finish(file);
  const char*j; while((j=tinyasr_file_next(file))!=NULL) printf("%s\n",j);
  double dt=now()-t1;
  fprintf(stderr,"audio_sec=%.2f decode_sec=%.3f realtime_x=%.1f threads=%d lang=%s\n",n/16000.0,dt,(n/16000.0)/dt,threads,tinyasr_file_lang(file));
  tinyasr_file_free(file); tinyasr_free(m); free(pcm);
  return 0;
}
