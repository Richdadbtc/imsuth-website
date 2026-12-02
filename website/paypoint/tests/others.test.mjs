import test from 'node:test';
import assert from 'node:assert/strict';
import {calculateOverhead} from '../lib/overhead.js';
const catalogue={items:[{code:'others',kind:'editable',requires_description:true,name:'Others',unit:'unit'}]};
test('Others requires description and calculates price times quantity with patient discount',()=>{
 const selection={code:'others',quantity:3,unit_amount:'250'};
 assert.equal(calculateOverhead(catalogue,[selection]).valid,false);
 const result=calculateOverhead(catalogue,[{...selection,description:'Custom service'}],'nhis');
 assert.equal(result.valid,true);assert.equal(result.baseCents,75000);assert.equal(result.netCents,67500);
 for(const description of ['   ','x'.repeat(201),'bad\nservice'])assert.equal(calculateOverhead(catalogue,[{...selection,description}]).valid,false);
});
