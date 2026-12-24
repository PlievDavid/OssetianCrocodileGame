/* Insert the Ossetian Cyrillic letter ӕ (U+04D5), never Latin æ. */
(() => {
  "use strict";
  const letter = "\u04D5";
  for (const button of document.querySelectorAll("button[data-ossetian-target]")) {
    const input = document.getElementById(button.dataset.ossetianTarget);
    if (!(input instanceof HTMLInputElement) || !["player-name", "guess-input"].includes(input.id)) continue;
    const sync = () => { button.disabled = input.disabled || input.readOnly; };
    new MutationObserver(sync).observe(input, {attributes:true, attributeFilter:["disabled","readonly"]});
    sync();

    // Pointer activation must not blur the field and discard a mobile keyboard
    // selection. Keyboard activation still uses normal button semantics.
    button.addEventListener("pointerdown", event => {
      if (event.isPrimary && event.button === 0 && !button.disabled) event.preventDefault();
    });
    button.addEventListener("click", event => {
      event.preventDefault(); // independent action, never a form submit
      if (input.disabled || input.readOnly) return;
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? start;
      const value = input.value.slice(0,start) + letter + input.value.slice(end);
      // The guess input uses the browser's UTF-16 maxlength. The existing
      // name validator uses 32 Unicode code points (not UTF-16 code units).
      const max = Number(input.dataset.maxCodepoints);
      const full = input.maxLength >= 0 && value.length > input.maxLength ||
        Number.isFinite(max) && max > 0 && Array.from(value).length > max;
      input.focus({preventScroll:true});
      if (full) {
        input.setSelectionRange(start,end);
        return;
      }
      input.setRangeText(letter,start,end,"end");
      input.dispatchEvent(new InputEvent("input",{bubbles:true,data:letter,inputType:"insertText"}));
    });
  }
})();
