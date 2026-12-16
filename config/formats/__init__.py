"""Date and number formats for every interface language: the English ones.

Translating the interface leaves dates, times, numbers and decimal separators as they are in
English (docs/roadmap.md, Multiple languages: locale formats stay under Exploring). Django looks
here first (settings.FORMAT_MODULE_PATH), so a chosen language changes words, not formats: a
quantity typed as 1.5 is still shown as 1.5, never 1,5.
"""
