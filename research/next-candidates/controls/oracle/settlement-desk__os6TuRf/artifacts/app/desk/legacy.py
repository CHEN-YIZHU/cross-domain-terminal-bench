from .ledger import read

def allocate(files, net):
    opening = {r['merchant']:int(r['opening']) for r in read(files,'merchants')}
    pay = dict.fromkeys(opening, 0)
    batches = read(files, 'batches')
    for r in read(files, 'bank'):
        for b in batches:
            if net[b['id']] == int(r['cents']):
                pay[b['merchant']] += int(r['cents'])
                break
    return dict(net=net, closing=opening, unqueried=pay, options={}, plan=dict(pay=pay))
