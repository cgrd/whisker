# SPDX-License-Identifier: MIT
# Stands in for transcribe.cpp so the end-to-end test needs no speech model:
#   cmake -B build-e2e -DFETCHCONTENT_SOURCE_DIR_TRANSCRIBE_CPP=$PWD/tests/fake-transcribe
add_library(transcribe STATIC fake_transcribe.cpp)
