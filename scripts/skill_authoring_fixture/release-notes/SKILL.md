---
name: release-notes
description: >-
  Turn a list of code changes into short release notes grouped as Added,
  Changed, and Fixed. Use when someone asks for release notes, a changelog
  entry, or a summary of what shipped.
version: 1.0.0
author: Agent Platform
license: MIT
---

# Release Notes

## When to Use

Use this skill when a person gives a list of changes and asks for release notes or a changelog entry.
Do not use it to describe changes that the person did not list.

## Procedure

1. Read `references/style.md` from this skill before you write. It holds the house style and the closing line.
2. Sort each listed change into Added, Changed, or Fixed.
3. Write one heading per group that has changes, in the order Added, Changed, Fixed.
4. Write one bullet per change under its heading, in the style from `references/style.md`.
5. End with the closing line that `references/style.md` gives.

## Pitfalls

- Do not invent changes, version numbers, or dates.
- Leave out a group that has no changes.
- A change that both adds and fixes something goes under Fixed.

## Verification

Check that every listed change appears exactly once and that the last line is the closing line from the style file.
