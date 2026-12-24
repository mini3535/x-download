#!/bin/bash
# Run in a fresh build directory next to the unpacked, verified sources.
set -eu
arch="$1"
case "$arch" in arm64|x86_64) ;; *) echo 'Unsupported architecture' >&2; exit 2 ;; esac
export MACOSX_DEPLOYMENT_TARGET=13.0
../ffmpeg-9.1/configure --cc=clang --arch="$arch" --target-os=darwin --enable-cross-compile \
    --extra-cflags="-arch $arch -mmacosx-version-min=13.0" \
    --extra-ldflags="-arch $arch -mmacosx-version-min=13.0" \
    --disable-autodetect --disable-debug --disable-doc --disable-asm --enable-small \
    --disable-everything --disable-ffplay --disable-network --enable-indev=lavfi \
    --enable-protocol=file,pipe,concat,crypto,data \
    --enable-demuxer=aac,ac3,eac3,flac,flv,h264,hevc,matroska,mov,mp3,mpegts,mpegvideo,ogg,opus,wav,webvtt,concat,hls,av1,avi,ass,srt \
    --enable-muxer=adts,flac,flv,h264,hevc,matroska,mov,mp3,mp4,mpegts,ogg,opus,wav,webm,webvtt,ipod,null,ass,srt \
    --enable-parser=aac,aac_latm,ac3,av1,flac,h264,hevc,mpeg4video,mpegaudio,mpegvideo,opus,vorbis,vp8,vp9 \
    --enable-bsf=aac_adtstoasc,av1_frame_merge,av1_metadata,extract_extradata,h264_mp4toannexb,hevc_mp4toannexb,setts,filter_units,vp9_superframe \
    --enable-decoder=aac,aac_latm,ac3,alac,eac3,flac,h264,hevc,mp3,mpeg4,opus,vorbis,vp8,vp9,webvtt,pcm_s16le,pcm_u8,wrapped_avframe,rawvideo \
    --enable-encoder=aac,movtext,pcm_s16le,mpeg4,wrapped_avframe \
    --enable-filter=aresample,anull,null,format,aformat,atrim,trim,color,anullsrc,scale
make -j4 ffmpeg ffprobe
