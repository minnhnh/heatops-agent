# Mock walkthrough source

This folder contains the editable HyperFrames composition for the [two-minute mock API walkthrough](../assets/heatops-mock-walkthrough.mp4). The video is silent and illustrates the verified output of `python scripts/demo_mock.py --scenario all`. It does not record a live n8n workflow.

From this folder, use Node.js 22+ and FFmpeg:

```powershell
npm run check
npm run dev
npm run render -- --output heatops-mock-walkthrough.mp4
```

The composition is pinned to HyperFrames 0.10.35 in `package.json`. Its eight scenes are in `compositions/`. After editing a claim, rerun the matching `scripts/demo_mock.py` scenario from the repository root and compare the video text with the output before publishing.
