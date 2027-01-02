#!/bin/bash
# Run in a fresh build directory next to the unpacked, verified sources.
set -eu
arch="${1:-}"
case "$arch" in arm64|x86_64) ;; *) echo 'Unsupported architecture' >&2; exit 2 ;; esac
export MACOSX_DEPLOYMENT_TARGET=13.0
../ffmpeg-9.1/configure --cc=clang --arch="$arch" --target-os=darwin --enable-cross-compile \
    --extra-cflags="-arch $arch -mmacosx-version-min=13.0" \
    --extra-ldflags="-arch $arch -mmacosx-version-min=13.0" \
    --disable-autodetect --disable-debug --disable-doc --disable-asm --enable-small \
    --disable-gpl --disable-version3 --disable-nonfree \
    --disable-everything --disable-ffplay --enable-indev=lavfi \
    --enable-network --enable-pthreads --enable-videotoolbox --enable-securetransport \
    --enable-protocol=file,pipe,concat,crypto,data,http,https,tcp,tls,rtmp,rtmps \
    --enable-demuxer=aac,ac3,eac3,flac,flv,h264,hevc,matroska,mov,mp3,mpegts,mpegvideo,m4v,ogg,opus,wav,webvtt,concat,hls,av1,avi,ass,srt \
    --enable-muxer=adts,flac,flv,h264,hevc,matroska,mov,mp3,mp4,mpegts,ogg,opus,wav,webm,webvtt,ipod,null,ass,srt,hls,segment \
    --enable-parser=aac,aac_latm,ac3,av1,flac,h264,hevc,mpeg4video,mpegaudio,mpegvideo,opus,vorbis,vp8,vp9 \
    --enable-bsf=aac_adtstoasc,av1_frame_merge,av1_metadata,extract_extradata,h264_mp4toannexb,hevc_mp4toannexb,setts,filter_units,vp9_superframe \
    --enable-decoder=aac,aac_latm,ac3,alac,eac3,flac,h264,hevc,mp3,mpeg4,opus,vorbis,vp8,vp9,webvtt,pcm_s16le,pcm_u8,wrapped_avframe,rawvideo \
    --enable-encoder=aac,movtext,pcm_s16le,mpeg4,wrapped_avframe,h264_videotoolbox \
    --enable-filter=aresample,anull,null,format,aformat,atrim,trim,color,anullsrc,scale

# Configure can silently drop requested components when an SDK dependency is
# unavailable. Check its result before building either cross-compiled slice.
# Use the macOS TLS and H.264 implementations; no external TLS or GPL library.
for feature in \
    CONFIG_NETWORK CONFIG_SECURETRANSPORT CONFIG_VIDEOTOOLBOX \
    CONFIG_H264_VIDEOTOOLBOX_ENCODER CONFIG_AAC_ENCODER \
    CONFIG_HLS_DEMUXER CONFIG_M4V_DEMUXER CONFIG_HLS_MUXER CONFIG_SEGMENT_MUXER \
    CONFIG_MATROSKA_MUXER CONFIG_MPEGTS_MUXER CONFIG_FLV_MUXER \
    CONFIG_FILE_PROTOCOL CONFIG_PIPE_PROTOCOL \
    CONFIG_HTTP_PROTOCOL CONFIG_HTTPS_PROTOCOL CONFIG_TCP_PROTOCOL \
    CONFIG_TLS_PROTOCOL CONFIG_RTMP_PROTOCOL CONFIG_RTMPS_PROTOCOL
do
    if ! grep -Eq "^#define $feature 1$" config.h config_components.h; then
        echo "Required FFmpeg capability $feature is disabled; check the macOS SDK and ffbuild/config.log." >&2
        exit 1
    fi
done
make -j4 ffmpeg ffprobe
