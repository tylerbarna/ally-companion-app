/** What people read for the entry that holds the saves of all emulators. The handheld keeps its own name for it. */
export function saveTitle(name: string): string {
  return name.replace(/^EmuDeck Saves/, 'Emulator saves');
}
