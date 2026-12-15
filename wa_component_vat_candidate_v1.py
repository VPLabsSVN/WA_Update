#!/usr/bin/env python3
"""WA component prices / VAT calculation candidate V1.

Pure gross-price calculation only, based on explicitly approved VAT rates.
No kiosk hooks, activation dates, database, network, fiscal submission,
payment or printing. Do not install as a replacement for live invoice core.
Money is integer euro cents, rates integer basis points (9.5% = 950).
The proposed policy rounds once per invoice VAT rate (half-up), then
allocates the rounded amount to lines deterministically. Commission this
policy only after accounting approval and actual FURS adapter tests.
"""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import argparse
import copy
import random

SCHEMA_VERSION=1
POLICY='gross_rate_group_half_up_largest_remainder_v1'
COMPONENTS={'single':('product',),'material_flowers':('material','flowers')}

def integer(value,minimum=0):
    if type(value) is not int or value<minimum:
        raise ValueError('Expected integer >= '+str(minimum))
    return value

def clean(value):
    if not isinstance(value,str) or not value.strip() or any(ord(x)<32 for x in value):
        raise ValueError('Missing or invalid label')
    return value.strip()

def half_up(value):
    """Round a nonnegative rational number to integer cents."""
    if value<0:raise ValueError('Negative amount')
    return (2*value.numerator+value.denominator)//(2*value.denominator)

def calculate(items,*,pricing_mode,approved_rates_bps):
    """Return canonical item/component lines and invoice VAT group totals.

    Expected item fields: panel_position, id, label, price_cents, components.
    Each component has kind, gross_cents, vat_rate_bps. Physical identity
    is kept once: component rows never become vend requests.
    The caller must pass the reviewed allowed rates; no default legal
    classification is inferred. Exempt and zero-rated flows are separate
    from this registered-VAT candidate.
    """
    if pricing_mode not in COMPONENTS:raise ValueError('Unknown pricing mode')
    allowed=frozenset(integer(x,1) for x in approved_rates_bps)
    if not allowed or any(x>10000 for x in allowed):
        raise ValueError('Invalid approved rate set')
    rows=[]
    seen=set()
    for item in items:
        pos=integer(item['panel_position'])
        iid=integer(item['id'],1)
        key=(pos,iid)
        if key in seen:raise ValueError('Duplicate physical compartment')
        seen.add(key)
        price=integer(item['price_cents'])
        if price==0:raise ValueError('Zero-value item')
        label=clean(item['label'])
        fields={}
        for part in item['components']:
            kind=part['kind']
            if kind not in COMPONENTS[pricing_mode] or kind in fields:
                raise ValueError('Invalid or duplicate component kind')
            gross=integer(part['gross_cents'])
            rate=integer(part['vat_rate_bps'],1)
            if rate not in allowed:raise ValueError('Tax rate not approved')
            fields[kind]={'kind':kind,'gross_cents':gross,'vat_rate_bps':rate}
        if set(fields)!=set(COMPONENTS[pricing_mode]):
            raise ValueError('Explicit component prices and rates required')
        ordered=[fields[k] for k in COMPONENTS[pricing_mode]]
        if sum(x['gross_cents'] for x in ordered)!=price:
            raise ValueError('Component prices do not match combined price')
        rows.append({'panel_position':pos,'id':iid,'label':label,
                     'price_cents':price,'components':ordered})
    if not rows:raise ValueError('Empty cart')
    rows.sort(key=lambda item:(item['panel_position'],item['id']))
    groups=defaultdict(list)
    for item in rows:
        for index,part in enumerate(item['components']):
            exact=Fraction(part['gross_cents']*part['vat_rate_bps'],
                           10000+part['vat_rate_bps'])
            groups[part['vat_rate_bps']].append(
                (exact,(item['panel_position'],item['id'],index),part))
    tax_groups=[]
    for rate,entries in sorted(groups.items()):
        group_gross=sum(p['gross_cents'] for _,_,p in entries)
        target=half_up(sum((a for a,_,_ in entries),Fraction(0)))
        floors=[a.numerator//a.denominator for a,_,_ in entries]
        remaining=target-sum(floors)
        # Deterministic largest-remainder distribution. Compartment identity
        # and component order break exact ties; cart ordering is immaterial.
        priority=sorted(range(len(entries)),
                        key=lambda i:(-(entries[i][0]-floors[i]),entries[i][1]))
        bonus=set(priority[:remaining])
        for i,(_,_,part) in enumerate(entries):
            vat=floors[i]+int(i in bonus)
            part['vat_cents']=vat
            part['net_cents']=part['gross_cents']-vat
            if part['net_cents']<0:raise AssertionError('Invalid allocation')
        if group_gross: # Suppress empty VAT groups, not physical components.
            tax_groups.append({'vat_rate_bps':rate,'gross_cents':group_gross,
                               'net_cents':group_gross-target,'vat_cents':target})
    gross=sum(x['price_cents'] for x in rows)
    net=sum(x['net_cents'] for x in tax_groups)
    vat=sum(x['vat_cents'] for x in tax_groups)
    if net+vat!=gross:raise AssertionError('Invoice totals disagree')
    return {'schema_version':SCHEMA_VERSION,'rounding_policy':POLICY,
            'pricing_mode':pricing_mode,'approved_rates_bps':sorted(allowed),
            'items':rows,'vat_groups':tax_groups,'total_cents':gross,
            'net_cents':net,'vat_cents':vat}

def verify(snapshot):
    """Recalculate from frozen input fields; rejects altered groups/lines.

    This is numeric consistency validation, not cryptographic integrity;
    the production lifecycle must still use its existing snapshot digest.
    """
    if snapshot.get('schema_version')!=SCHEMA_VERSION or snapshot.get('rounding_policy')!=POLICY:
        raise ValueError('Unsupported snapshot version or policy')
    expected=calculate(snapshot['items'],pricing_mode=snapshot['pricing_mode'],
                       approved_rates_bps=snapshot['approved_rates_bps'])
    if expected!=snapshot:raise ValueError('Component snapshot mismatch')
    return expected

def furs_vat_fields(snapshot):
    """Exact Decimal values for adapter serialization; not a full request.
    No JSON float conversion or signing is performed here.
    """
    calculation=verify(snapshot)
    return [{'VAT':[{'TaxRate':Decimal(g['vat_rate_bps'])/100,
                     'TaxableAmount':Decimal(g['net_cents'])/100,
                     'TaxAmount':Decimal(g['vat_cents'])/100}
                    for g in calculation['vat_groups']]}]

def self_test():
    allowed=(950,2200)
    def item(i,m,f,mr=2200,fr=950,pos=0):
        return {'id':i,'panel_position':pos,'label':f'Item {i}',
                'price_cents':m+f,
                'components':[{'kind':'material','gross_cents':m,'vat_rate_bps':mr},
                              {'kind':'flowers','gross_cents':f,'vat_rate_bps':fr}]}
    def calc(items,mode='material_flowers'):
        return calculate(items,pricing_mode=mode,approved_rates_bps=allowed)
    def rejects(fn):
        try:fn()
        except (ValueError,TypeError,KeyError):return
        raise AssertionError('Expected validation failure')
    a=calc([item(11,2000,3000)])
    assert (a['total_cents'],a['net_cents'],a['vat_cents'])==(5000,4379,621)
    assert furs_vat_fields(a)==[{'VAT':[
        dict(TaxRate=Decimal('9.5'),TaxableAmount=Decimal('27.40'),TaxAmount=Decimal('2.60')),
        dict(TaxRate=Decimal('22'),TaxableAmount=Decimal('16.39'),TaxAmount=Decimal('3.61'))]}]
    b=calc([item(1,111,200),item(1,133,300,pos=1)])
    assert len(b['items'])==2 and b['total_cents']==744
    assert b==calc([item(1,133,300,pos=1),item(1,111,200)])
    assert len(calc([item(1,2000,0)])['vat_groups'])==1
    assert len(calc([item(1,500,500,950,950)])['vat_groups'])==1
    assert calc([dict(id=1,panel_position=0,label='Legacy VAT item',price_cents=2700,
                      components=[dict(kind='product',gross_cents=2700,vat_rate_bps=950)])],
                'single')['total_cents']==2700
    rejects(lambda:calc([item(1,1,1),item(1,1,1)]))
    rejects(lambda:calc([item(1,-1,200)]))
    rejects(lambda:calc([item(1,100,200,500,950)]))
    rejects(lambda:calc([item(1,0,0)]))
    bad=item(1,100,200);bad['price_cents']+=1
    rejects(lambda:calc([bad]))
    bad=item(1,100,200);bad['components'].pop()
    rejects(lambda:calc([bad]))
    bad=copy.deepcopy(a);bad['vat_groups'][0]['vat_cents']+=1
    rejects(lambda:verify(bad))
    bad=copy.deepcopy(a);bad['items'][0]['components'][0]['net_cents']+=1
    rejects(lambda:verify(bad))
    rng=random.Random(23)
    for _ in range(500):
        cart=[item(i,rng.randrange(1,10000),rng.randrange(10000),
                   rng.choice(allowed),rng.choice(allowed)) for i in range(1,rng.randint(2,20))]
        z=calc(cart)
        assert z==calc(list(reversed(cart)))==verify(z)
        assert z['total_cents']==sum(x['price_cents'] for x in cart)
        for group in z['vat_groups']:
            parts=[p for x in z['items'] for p in x['components'] if p['vat_rate_bps']==group['vat_rate_bps']]
            assert all(p['net_cents']+p['vat_cents']==p['gross_cents'] for p in parts)
            for k in ('net_cents','vat_cents','gross_cents'):
                assert sum(p[k] for p in parts)==group[k]
            assert group['vat_cents']==half_up(Fraction(group['gross_cents']*group['vat_rate_bps'],10000+group['vat_rate_bps']))
    print('PASS: 50 EUR dual-rate example, single-component VAT, same-rate aggregation,'
          ' 500 deterministic mixed carts, rounding, input rejection, frozen totals verification.')
    print('CANDIDATE ONLY: no live fiscalization, payment, storage or UI changes.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--self-test',action='store_true',required=True)
    p.parse_args()
    self_test()
