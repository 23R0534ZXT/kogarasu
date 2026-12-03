import {Composition, registerRoot, Still} from 'remotion';
import {Demo, Poster, duration, fps} from './Demo';
import {FullGuide, GuideCards, cardDuration, fullDuration} from './Guide';
import '@fontsource/barlow-condensed/latin-700.css';
import '@fontsource/barlow-condensed/latin-800.css';
import '@fontsource/ibm-plex-mono/latin-500.css';
import '@fontsource/instrument-sans/latin-500.css';
import '@fontsource/instrument-sans/latin-600.css';
import './style.css';
import {Roadmap} from './Roadmap';
import {ProductFilm, ProductPoster, productSeconds, productFps} from './ProductFilm';
import {Walkthrough, WalkthroughPoster, walkthroughSeconds} from './Walkthrough';

const Root = () => (
  <>
    <Composition id="KogarasuProductFilm" component={ProductFilm} width={1920} height={1080} fps={productFps} durationInFrames={productSeconds * productFps} />
    <Still id="KogarasuProductPoster" component={ProductPoster} width={1600} height={750} />
    <Composition id="KogarasuDemo" component={Walkthrough} width={1920} height={1080} fps={24} durationInFrames={walkthroughSeconds * 24} />
    <Composition id="KogarasuReferenceGuide" component={FullGuide} width={1920} height={1080} fps={fps} durationInFrames={Math.round(fullDuration * fps)} />
    <Composition id="KogarasuHighlights" component={Demo} width={1920} height={1080} fps={fps} durationInFrames={Math.round(duration * fps)} />
    <Composition id="KogarasuGuideCards" component={GuideCards} width={1920} height={1080} fps={fps} durationInFrames={Math.round(cardDuration * fps)} />
    <Still id="KogarasuPoster" component={WalkthroughPoster} width={1600} height={750} />
    <Still id="KogarasuReferencePoster" component={Poster} width={1600} height={750} />
    <Still id="KogarasuRoadmap" component={Roadmap} width={1600} height={700} />
  </>
);

registerRoot(Root);
