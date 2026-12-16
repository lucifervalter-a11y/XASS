'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { parseLyrics, currentLine } = require('../assets/miniapp-presentation.js');

test('real line times, gaps, boundaries and backwards seek', () => {
  const { lines } = parseLyrics({ synced: true, lines: [
    { start: 5.7, end: 9, text: 'Тест два', translation: 'Sample two' },
    { start: 1, end: 4.3, text: 'Тест один', pronunciation: 'Test odin' }
  ] });
  assert.equal(lines[1].translation, 'Sample two');
  assert.equal(lines[0].pronunciation, 'Test odin');
  assert.deepEqual([0,1,4.29,4.3,5.7,8,9,2].map(t => currentLine(lines, t)), [-1,0,0,-1,1,1,-1,0]);
});
test('plain lyrics stay plain; malformed time ranges are not silently approximated', () => {
  assert.deepEqual(parseLyrics({synced: true, text:'Одна строка', lines:[
    {start:-1,end:3,text:'bad'}, {start:80,end:10,text:'bad'}, {start:'1',end:42,text:'bad'}
  ]}), {lines:[],synced:false,text:'Одна строка'});
  assert.equal(parseLyrics({synced:false,lines:[{start:1,end:10,text:'OK'}]}).synced, false);
});
