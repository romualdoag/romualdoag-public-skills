# Limits and ethics

## Accuracy, in plain words
- This is a screening aid. Models make mistakes in both directions and nobody has measured them on
  your library.
- False positives are likely on: swimwear and beach photos, babies and bath photos, medical
  images, art and statues, shirtless torsos, skin-coloured close-ups and gradients.
- False negatives are likely on: drawings and anime, memes, unusual poses, low light, partial
  crops, rotated images, and short events inside long videos (only ~20 frames plus scene changes
  are examined).
- CLIP-style models are documented to perform unevenly across skin tones and genders; the detector
  has no published bias analysis. Review results with that in mind and never use them to judge a person.
- The thresholds were calibrated on a small labelled sample (S04; see `thresholds.md`) and stay provisional until recalibrated with more labels. `sensitive` means "both models agreed", not "certainly".
- Tool output about what is in a photo is a hint for YOUR review, not evidence of anything.

## If you suspect sexual content involving a child
Stop. Do not copy, move, share, upload, convert or keep investigating the files, and do not run
more tools on them. Do not try to estimate anyone's age with this or any tool (this skill
deliberately has no age feature). Report to your local authorities or national hotline (for
example the police, or the NCMEC CyberTipline in the US, or SaferNet in Brazil) and follow
their instructions. An agent that meets this situation must stop and tell the user to do exactly this.

## Handling
Reports contain paths and blurred previews of private material: keep them local, delete them when done.
