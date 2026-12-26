import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

test('pick results are split by region next to the hit rate the prices implied', async () => {
  const server = await createServer({configFile:false,root:fileURLToPath(new URL('../../',import.meta.url)),esbuild:{jsx:'automatic'},optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,watch:null,hmr:false},appType:'custom'});
  try {
    const {GamePickPerformance} = await server.ssrLoadModule('/src/components/PregameRecommendation.jsx');
    const text = (data) => renderToStaticMarkup(createElement(GamePickPerformance,{data})).replace(/<[^>]*>/g, '');
    const base = {settled:30,decided:30,hits:17,hit_rate:17/30,roi:-.147,pending:2};
    const row = (hits, decided, expected) => ({hits,decided,hit_rate:hits/decided,expected_hit_rate:expected,roi:-.1});
    const split = text({...base,regions:{home:row(6,8,.61),overseas:row(11,22,.62)}});
    assert.match(split, /국내와 아시아 · 적중률 75\.0% \(6\/8\) · 배당 기준 예상 61\.0%/);
    assert.match(split, /해외 · 적중률 50\.0% \(11\/22\) · 배당 기준 예상 62\.0%/);
    assert.match(split, /경기 수가 적으면/);
    assert.doesNotMatch(text(base), /국내와 아시아|경기 수가 적으면/);
    assert.doesNotMatch(text({...base,regions:{home:row(0,0,null),overseas:row(1,2,.6)}}), /국내와 아시아/);
  } finally { await server.close(); }
});
