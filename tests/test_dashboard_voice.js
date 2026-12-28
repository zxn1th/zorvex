/* Exercise the dashboard's real resampler with synthetic audio and no account. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const html = fs.readFileSync(path.join(__dirname, '../dashboard/static/app.html'), 'utf8');
const source = html.slice(html.indexOf('const PHONE_MIC_RATE ='), html.indexOf('function stopVoice('));
const { createPhoneResampler, createPhoneCapture } = vm.runInNewContext(
  source + '\n({ createPhoneResampler, createPhoneCapture })'
);

function makeTone(rate, hz, samples) {
  return Float32Array.from({ length: samples }, (_, i) => .6 * Math.sin(2 * Math.PI * hz * i / rate));
}

function processBlocks(input, blockSize, callback) {
  for (let start = 0; start < input.length; start += blockSize) {
    callback(input.subarray(start, start + blockSize));
  }
}

function resample(rate, input, blockSize) {
  const output = [];
  const process = createPhoneResampler(rate);
  processBlocks(input, blockSize, block => process(block, sample => output.push(sample)));
  return output;
}

function rms(samples) {
  const settled = samples.slice(128);
  return Math.sqrt(settled.reduce((sum, sample) => sum + sample ** 2, 0) / settled.length);
}

for (const rate of [44100, 48000]) {
  test(`128-sample input blocks at ${rate} Hz preserve the 16 kHz clock and phase`, () => {
    const input = makeTone(rate, 1373, rate * 4 + 113);
    const fragmented = resample(rate, input, 128);
    assert.equal(fragmented.length, Math.floor(input.length * 16000 / rate));
    assert.deepEqual(fragmented, resample(rate, input, input.length));
  });

  test(`${rate} Hz downsampling preserves speech and suppresses aliased treble`, () => {
    const pass = rms(resample(rate, makeTone(rate, 1000, rate / 2), 128));
    const stop = rms(resample(rate, makeTone(rate, 12000, rate / 2), 128));
    assert.ok(pass > 12500, `1 kHz speech-band RMS: ${pass}`);
    assert.ok(stop < pass * .1, `12 kHz alias RMS: ${stop}`);
  });
}

test('native 16 kHz capture sends only complete little-endian PCM16 frames', () => {
  const packets = [];
  const capture = createPhoneCapture(16000, packet => packets.push(Buffer.from(new Uint8Array(packet))));
  const positive = new Float32Array(1024).fill(.25);
  const negative = new Float32Array(1024).fill(-.25);
  capture(positive.subarray(0, 1023));
  assert.equal(packets.length, 0);
  capture(positive.subarray(1023));
  processBlocks(negative, 128, capture);
  assert.equal(packets.length, 2);
  assert.equal(packets[0].length, 2048);
  assert.equal(packets[0].readInt16LE(0), 8192);
  assert.equal(packets[0].readInt16LE(2046), 8192);
  assert.equal(packets[1].readInt16LE(0), -8192);
});

test('stop flush retains final full samples without zero-padding or replay', () => {
  const packets = [];
  const capture = createPhoneCapture(16000, packet => packets.push(Buffer.from(new Uint8Array(packet))));
  capture(new Float32Array([.25, -.5, NaN, Infinity]));
  assert.equal(packets.length, 0);
  capture.flush();
  capture.flush();
  assert.equal(packets.length, 1);
  assert.equal(packets[0].length, 8);
  assert.deepEqual([0, 2, 4, 6].map(offset => packets[0].readInt16LE(offset)), [8192, -16384, 0, 0]);
});
