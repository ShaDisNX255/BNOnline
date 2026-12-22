/* A synthetic libretro test core. It implements no GBA emulation or game data. */
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
typedef bool (*environment)(unsigned, void *);
typedef void (*video)(const void*,unsigned,unsigned,size_t);
typedef void (*sample)(int16_t,int16_t);
typedef size_t (*batch)(const int16_t*,size_t);
typedef void (*poll)(void);
typedef int16_t (*input)(unsigned,unsigned,unsigned,unsigned);
struct info { const char *name,*version,*exts; bool fullpath,block_extract; };
struct game { const char *path; const void *data; size_t size; const char *meta; };
struct geom { unsigned w,h,mw,mh; float aspect; };
struct timing { double fps,rate; };
struct av { struct geom g; struct timing t; };
struct variable {const char *key,*value;};
static environment env;
static video vid;
static batch audio;
static poll ipoll;
static input keys;
static uint8_t ram[131072];
static uint8_t ewram[262144], iwram[32768];
struct memdesc {uint64_t flags; void *ptr; size_t offset,start,select,disconnect,len; const char *space;};
struct memmap {const struct memdesc *descriptors; unsigned count;};
static void write32(unsigned off,uint32_t value) {memcpy(ewram+off,&value,4);}
static void world_init(void) {
    memset(ewram,0,sizeof ewram); memset(iwram,0,sizeof iwram);
    iwram[0]=4; write32(0x93b0,0x03000000); write32(0x93bc,0x02001000);
    ewram[0x1b80]=4; ewram[0x1b84]=0x80; ewram[0x1b85]=1;
    ewram[0x9f48]=4; ewram[0x9f49]=4; ewram[0x9f50]=2;
    write32(0x9f5c,100u<<16); write32(0x9f60,200u<<16);
    write32(0x103c,100u<<16); write32(0x1040,200u<<16);
    struct memdesc d[]={{0,ewram,0,0x02000000,0xff000000,0,sizeof ewram,NULL},
                        {0,iwram,0,0x03000000,0xff000000,0,sizeof iwram,NULL}};
    struct memmap m={d,2};
    env(36|0x10000,&m);
}
static uint16_t picture[240*160];
static int16_t sound[1600];
static unsigned count;
static uint8_t first;
unsigned retro_api_version(void){return 1;}
void retro_get_system_info(struct info *i){*i=(struct info){"mGBA interface probe","TEST","gba",false,false};}
void retro_set_environment(environment e){env=e;}
void retro_set_video_refresh(video v){vid=v;}
void retro_set_audio_sample(sample a){(void)a;}
void retro_set_audio_sample_batch(batch a){audio=a;}
void retro_set_input_poll(poll a){ipoll=a;}
void retro_set_input_state(input a){keys=a;}
void retro_init(void){
 unsigned fmt=2; env(10,&fmt);
 struct variable v[]={{"mgba_use_bios","Use BIOS; ON|OFF"},{NULL,NULL}};
 env(16,v);
}
void retro_deinit(void){}
bool retro_load_game(const struct game *g){
 if(!g||g->size<8||!g->data) return false;
 memset(ram,255,sizeof ram);
 count=0;
 world_init();
 return true;
}
void retro_unload_game(void){}
void retro_get_system_av_info(struct av *a){*a=(struct av){{240,160,240,160,1.5f},{60,48000}};}
void retro_set_controller_port_device(unsigned p,unsigned d){(void)p;(void)d;}
void *retro_get_memory_data(unsigned id){return id==0?ram:NULL;}
/* Mirror mGBA's 128 KiB detection buffer, then report 32 KiB SRAM. */
size_t retro_get_memory_size(unsigned id){return id==0?(count==0?sizeof ram:32768):0;}
void retro_run(void){
 struct variable v={"mgba_use_bios",NULL};
 if(!env(15,&v)||strcmp(v.value,"OFF")) {env(7,NULL);return;}
 ipoll();
 int a=keys(0,1,0,8);
 if(count==0)first=ram[0];
 if(count==1){
   ram[0]=(first==255)?9:(uint8_t)(first+1);
   ram[1]=a==1?1:0;
 }
 /* two frames of a changing save before it stabilizes. */
 if(count==2)ram[2]=42;
 for(size_t i=0;i<sizeof picture/sizeof *picture;i++)picture[i]=0x07e0;
 vid(picture,240,160,480);
 audio(sound,800);
 count++;
}

